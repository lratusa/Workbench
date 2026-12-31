//! A single child owns the pseudo console. Input can never fall through to a shell.
use std::{fs::File, io::{self,Read,Write}, mem::size_of, os::windows::io::{AsRawHandle,FromRawHandle},
    path::Path,ptr::{null,null_mut},thread,time::Duration};
use windows_sys::Win32::{Foundation::*, System::{Console::*,Pipes::CreatePipe,Threading::*}};

pub fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain(Some(0)).collect()}
fn ok(b:i32)->io::Result<()>{if b!=0{Ok(())}else{Err(io::Error::last_os_error())}}
fn pipe()->io::Result<(File,File)>{
    let (mut rd,mut wr)=(null_mut(),null_mut());
    unsafe{
        ok(CreatePipe(&mut rd,&mut wr,null(),0))?;
        Ok((File::from_raw_handle(rd),File::from_raw_handle(wr)))
    }
}
pub struct Terminal { pub h:HPCON }
impl Drop for Terminal { fn drop(&mut self){unsafe{ClosePseudoConsole(self.h)}} }
pub struct Child { pub pid:u32, pub handle:File }
impl Child{
    pub fn alive(&self)->bool{unsafe{WaitForSingleObject(self.handle.as_raw_handle(),0)==WAIT_TIMEOUT}}
    pub fn wait(&self,ms:u32)->bool{unsafe{WaitForSingleObject(self.handle.as_raw_handle(),ms)==WAIT_OBJECT_0}}
    pub fn code(&self)->u32{
        let mut code=1;
        unsafe{GetExitCodeProcess(self.handle.as_raw_handle(),&mut code);}
        code
    }
}
pub fn create(size:COORD)->io::Result<(Terminal,File,File)> {
    let (input,send)=pipe()?;
    let (read,output)=pipe()?;
    let mut h=0;
    unsafe{
        let err=CreatePseudoConsole(size,input.as_raw_handle(),output.as_raw_handle(),0,&mut h);
        if err<0{return Err(io::Error::from_raw_os_error(err));}
    }
    Ok((Terminal{h},send,read))
}
impl Terminal{
    pub fn spawn(&self,exe:&Path,args:&[String])->io::Result<Child>{
        let program=exe.to_str().ok_or(io::ErrorKind::InvalidInput)?;
        let mut line=format!("\"{program}\"");
        for arg in args {
            if arg.contains(['\0','"']) || arg.ends_with('\\') {return Err(io::ErrorKind::InvalidInput.into());}
            line.push_str(&format!(" \"{arg}\""));
        }
        let mut cmd=wide(&line);
        unsafe{
            let mut bytes=0;
            InitializeProcThreadAttributeList(null_mut(),1,0,&mut bytes);
            if bytes==0 || bytes>16384 {return Err(io::Error::last_os_error())}
            let mut buf=vec![0usize;bytes.div_ceil(size_of::<usize>())];
            let mut si=STARTUPINFOEXW::default();
            si.StartupInfo.cb=size_of::<STARTUPINFOEXW>() as u32;
            si.lpAttributeList=buf.as_mut_ptr().cast();
            ok(InitializeProcThreadAttributeList(si.lpAttributeList,1,0,&mut bytes))?;
            let mut info=PROCESS_INFORMATION::default();
            let setup=ok(UpdateProcThreadAttribute(si.lpAttributeList,0,PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE as usize,
                self.h as *const _,size_of::<HPCON>(),null_mut(),null()));
            let result=setup.and_then(|_|ok(CreateProcessW(wide(program).as_ptr(),cmd.as_mut_ptr(),
                null(),null(),0,EXTENDED_STARTUPINFO_PRESENT,null(),null(),&si.StartupInfo,&mut info)));
            DeleteProcThreadAttributeList(si.lpAttributeList);
            result?;
            CloseHandle(info.hThread);
            Ok(Child{pid:info.dwProcessId,handle:File::from_raw_handle(info.hProcess)})
        }
    }
    pub fn resize(&self,size:COORD){
        unsafe{ResizePseudoConsole(self.h,size);}
    }
}

fn input()->HANDLE {unsafe{GetStdHandle(STD_INPUT_HANDLE)}}
fn output()->HANDLE {unsafe{GetStdHandle(STD_OUTPUT_HANDLE)}}
pub fn dimensions()->Option<COORD>{
    let mut info=CONSOLE_SCREEN_BUFFER_INFO::default();
    if unsafe{GetConsoleScreenBufferInfo(output(),&mut info)}==0{return None;}
    let w=info.srWindow;
    Some(COORD{X:(w.Right-w.Left+1).clamp(20,600),Y:(w.Bottom-w.Top+1).clamp(5,300)})
}
pub struct Modes {read:u32,write:u32}
impl Modes{
    pub fn take()->io::Result<Self>{
        let (mut read,mut write)=(0,0);
        unsafe{
            ok(GetConsoleMode(input(),&mut read))?;
            ok(GetConsoleMode(output(),&mut write))?;
            let modes=Self{read,write};
            ok(SetConsoleMode(input(),ENABLE_VIRTUAL_TERMINAL_INPUT|ENABLE_EXTENDED_FLAGS))?;
            ok(SetConsoleMode(output(),write|ENABLE_VIRTUAL_TERMINAL_PROCESSING|ENABLE_PROCESSED_OUTPUT|DISABLE_NEWLINE_AUTO_RETURN))?;
            Ok(modes)
        }
    }
}
impl Drop for Modes{
    fn drop(&mut self){
        unsafe{SetConsoleMode(input(),self.read);SetConsoleMode(output(),self.write);}
    }
}
pub fn keyboard(busy:&std::sync::atomic::AtomicBool,mut local:impl FnMut(&[u8])->bool){
    use std::sync::atomic::Ordering::SeqCst;
    let mut buf=[0u16;2048];
    let mut pending=None;
    loop {
        let mut n=0;
        if unsafe{ReadConsoleW(input(),buf.as_mut_ptr().cast(),buf.len() as u32,&mut n,null())}==0{break}
        if n==0{thread::sleep(Duration::from_millis(20));continue;}
        busy.store(true,SeqCst);
        let mut chars=Vec::with_capacity(n as usize+1);
        if let Some(hi)=pending.take(){chars.push(hi);}
        chars.extend_from_slice(&buf[..n as usize]);
        if chars.last().is_some_and(|x|(0xd800..=0xdbff).contains(x)){pending=chars.pop();}
        if !chars.is_empty() && !local(String::from_utf16_lossy(&chars).as_bytes()){break;}
        busy.store(pending.is_some(),SeqCst);
    }
}
fn display(s:&str)->io::Result<()>{
    let chars=s.encode_utf16().collect::<Vec<_>>();
    let mut pos=0;
    while pos<chars.len(){
        let mut n=0;
        unsafe{ok(WriteConsoleW(output(),chars[pos..].as_ptr(),(chars.len()-pos) as u32,&mut n,null()))?;}
        if n==0{return Err(io::ErrorKind::WriteZero.into())}
        pos+=n as usize;
    }
    Ok(())
}
/// Don't tear a UTF-8 character at the boundary of a pipe read. Output stays on the PC.
pub fn forward(mut src:File,activity:std::sync::Arc<crate::bridge::Activity>){
    let mut buf=[0u8;16384];
    let mut tail=0;
    loop{
        let Ok(n)=src.read(&mut buf[tail..]) else{break};
        if n==0{break;}
        activity.event();
        let end=n+tail;
        let cut=match std::str::from_utf8(&buf[..end]){
            Ok(s)=>s.len(),
            Err(e) if e.error_len().is_none()=>e.valid_up_to(),
            Err(_)=>end
        };
        if display(&String::from_utf8_lossy(&buf[..cut])).is_err(){break;}
        tail=end-cut;
        buf.copy_within(cut..end,0);
    }
}
pub fn reset(){
    let _=display("\x1b[0m\x1b[?25h\x1b[?2004l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l");
    let _=io::stdout().flush();
}

/// Check the host's physical input buffer as well as the child's console.
/// A failed check is treated as local activity.
pub fn keyboard_pending()->bool{
    unsafe{
        let mut events=[INPUT_RECORD::default();32];
        let mut n=0;
        if PeekConsoleInputW(input(),events.as_mut_ptr(),32,&mut n)==0 || n==32 {return true;}
        let mut selection=CONSOLE_SELECTION_INFO::default();
        (GetConsoleSelectionInfo(&mut selection)!=0 && selection.dwFlags&CONSOLE_SELECTION_NOT_EMPTY!=0) ||
            events[..n as usize].iter().any(|r|r.EventType==KEY_EVENT as u16 && r.Event.KeyEvent.bKeyDown!=0)
    }
}

/// Keep the phone's short window identifier visible locally. Preserve any
/// title set by the CLI and restore the original shell title on normal exit.
pub struct Caption{original:String,prefix:String}
impl Caption{
    fn read()->Option<String>{
        let mut chars=[0u16;4096];
        let n=unsafe{GetConsoleTitleW(chars.as_mut_ptr(),chars.len() as u32)} as usize;
        if n>=chars.len(){return None;}
        Some(String::from_utf16_lossy(&chars[..n]))
    }
    fn write(title:&str){unsafe{SetConsoleTitleW(wide(title).as_ptr());}}
    pub fn capture()->Self{Self{original:Self::read().unwrap_or_default(),prefix:String::new()}}
    pub fn label(&mut self,prefix:String){
        if !self.prefix.is_empty(){
            if let Some(title)=Self::read(){
                if let Some(tail)=title.strip_prefix(&self.prefix){
                    Self::write(&format!("{prefix}{tail}"));
                }
            }
        }
        self.prefix=prefix;self.refresh();
    }
    pub fn refresh(&self){
        if self.prefix.is_empty(){return;}
        if let Some(title)=Self::read(){
            if title.starts_with(&self.prefix){return;}
            let tail=if title.trim().is_empty() || title==self.original{String::new()}else{format!("  ·  {title}")};
            Self::write(&format!("{}{tail}",self.prefix));
        }
    }
}
impl Drop for Caption{
    fn drop(&mut self){
        if !self.prefix.is_empty() && Self::read().is_some_and(|v|v.starts_with(&self.prefix)){
            Self::write(&self.original);
        }
    }
}
