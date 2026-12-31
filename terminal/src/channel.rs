//! Local-only control pipe. The original desktop launch owns the one server
//! handle, and the client verifies its PID before writing a single byte.
use std::{fs::{self,File},io::{self,Read,Write},mem::size_of,os::windows::io::{AsRawHandle,FromRawHandle},
    path::{Path,PathBuf},ptr::null_mut,sync::Arc,thread,time::{Duration,Instant}};
use serde_json::{json,Value};
use windows_sys::Win32::{Foundation::*,NetworkManagement::IpHelper::*,
    Security::{Authorization::*,Cryptography::*,SECURITY_ATTRIBUTES},Storage::FileSystem::*,
    System::{Pipes::*,Threading::{GetCurrentProcess,GetProcessTimes}}};
use crate::{pty::wide,bridge::Session};

fn nonce()->io::Result<String>{
    let mut b=[0u8;16];
    if unsafe{BCryptGenRandom(null_mut(),b.as_mut_ptr(),16,BCRYPT_USE_SYSTEM_PREFERRED_RNG)}!=0{
        return Err(io::Error::other("random unavailable"))
    }
    Ok(b.iter().map(|v|format!("{v:02x}")).collect())
}
fn born(proc:HANDLE)->io::Result<u64>{
    unsafe{
        let [mut a,mut b,mut c,mut d]=[FILETIME::default();4];
        if GetProcessTimes(proc,&mut a,&mut b,&mut c,&mut d)==0{return Err(io::Error::last_os_error());}
        Ok(((a.dwHighDateTime as u64)<<32)|a.dwLowDateTime as u64)
    }
}
fn pipe(name:&str)->io::Result<File>{
    unsafe{
        let mut sd=null_mut();
        let acl=wide("D:P(A;;GA;;;OW)(A;;GA;;;SY)");
        if ConvertStringSecurityDescriptorToSecurityDescriptorW(acl.as_ptr(),SDDL_REVISION_1,&mut sd,null_mut())==0{
            return Err(io::Error::last_os_error());
        }
        let attrs=SECURITY_ATTRIBUTES{nLength:size_of::<SECURITY_ATTRIBUTES>()as u32,lpSecurityDescriptor:sd,bInheritHandle:0};
        let h=CreateNamedPipeW(wide(name).as_ptr(),PIPE_ACCESS_DUPLEX|FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_MESSAGE|PIPE_READMODE_MESSAGE|PIPE_REJECT_REMOTE_CLIENTS|PIPE_WAIT,1,2048,16384,500,&attrs);
        let err=io::Error::last_os_error();
        LocalFree(sd);
        if h==INVALID_HANDLE_VALUE{return Err(err);}
        Ok(File::from_raw_handle(h))
    }
}
/// Require that the connection comes directly from the existing authenticated
/// loopback-only service. No phone-supplied port or process identifier is used.
fn owner(pid:u32)->bool{
    #[cfg(debug_assertions)]
    if let Ok(p)=std::env::var("WB_FIXTURE_CLIENT"){
        return p.parse::<u32>().ok()==Some(pid);
    }
    unsafe{
        let mut n=0u32;
        GetExtendedTcpTable(null_mut(),&mut n,0,2,TCP_TABLE_OWNER_PID_LISTENER,0);
        if !(4..=1_048_576).contains(&n){return false;}
        let mut table=vec![0u32;n.div_ceil(4)as usize+256];
        let mut bytes=(table.len()*4)as u32;
        if GetExtendedTcpTable(table.as_mut_ptr().cast(),&mut bytes,0,2,TCP_TABLE_OWNER_PID_LISTENER,0)!=0{return false;}
        let count=table[0]as usize;
        if count>(table.len()-1)*4/size_of::<MIB_TCPROW_OWNER_PID>(){return false;}
        let rows=std::slice::from_raw_parts(table.as_ptr().add(1).cast::<MIB_TCPROW_OWNER_PID>(),count);
        rows.iter().any(|r|r.dwOwningPid==pid && r.dwLocalAddr.to_ne_bytes()==[127,0,0,1] &&
            u16::from_be(r.dwLocalPort as u16)==18473)
    }
}

struct Server {file:File, key:String, id:String}
impl Server {
    fn request(&mut self,session:&Session)->io::Result<()>{
        let h=self.file.as_raw_handle();
        let mut pid=0;
        if unsafe{GetNamedPipeClientProcessId(h,&mut pid)}==0 || !owner(pid){return Ok(());}
        let start=Instant::now();
        let mut available=0;
        loop{
            if unsafe{PeekNamedPipe(h,null_mut(),0,null_mut(),&mut available,null_mut())}==0{return Ok(());}
            if available>0{break;}
            if start.elapsed()>Duration::from_millis(900){return Ok(());}
            thread::sleep(Duration::from_millis(10));
        }
        if available>16384{return Ok(());}
        let mut data=[0u8;16384];
        let n=self.file.read(&mut data)?;
        let Ok(req)=serde_json::from_slice::<Value>(&data[..n]) else{return Ok(())};
        if req["key"]!=self.key || req["id"]!=self.id || req["v"]!=1{return Ok(());}
        let response=session.handle(&req).to_string();
        self.file.write_all(response.as_bytes())?;
        // Give the client time to acknowledge the reply. Never block on a missing reader.
        while start.elapsed()<Duration::from_secs(6) {
            if unsafe{PeekNamedPipe(h,null_mut(),0,null_mut(),&mut available,null_mut())}==0 || available>0{break;}
            thread::sleep(Duration::from_millis(10));
        }
        Ok(())
    }
    fn run(mut self,source:std::sync::Weak<Session>){
        let h=self.file.as_raw_handle();
        while source.upgrade().is_some_and(|s|s.child.alive()){
            if unsafe{ConnectNamedPipe(h,null_mut())}!=0 || unsafe{GetLastError()}==ERROR_PIPE_CONNECTED{
                if let Some(session)=source.upgrade(){let _=self.request(&session);}
            }
            unsafe{DisconnectNamedPipe(h);}
        }
    }
}
pub struct Registration(PathBuf);
impl Registration{
    pub fn caption(&self,agent:&str)->String{
        let name=match agent{"claude"=>"Claude","codex"=>"Codex","gemini"=>"Gemini","kimi"=>"Kimi",_=>"CLI"};
        let id=self.0.file_stem().and_then(|v|v.to_str()).unwrap_or("------");
        format!("{name} #{}",&id[id.len()-6..])
    }
}
impl Drop for Registration{fn drop(&mut self){let _=fs::remove_file(&self.0);}}
pub fn register(session:Arc<Session>,folder:&Path,version:&str,exe:&Path)->io::Result<Registration>{
    fs::create_dir_all(folder)?;
    let id=nonce()?;
    let key=nonce()?;
    let channel=format!(r"\\.\pipe\WorkbenchMobile-{id}");
    let server=Server{file:pipe(&channel)?,id:id.clone(),key:key.clone()};
    let record=json!({"v":1,"id":id,"key":key,"agent":session.agent,"cli_version":version,
        "pid":std::process::id(),"born":born(unsafe{GetCurrentProcess()})?,
        "child":session.child.pid,"child_born":born(session.child.handle.as_raw_handle())?,
        "cwd":std::env::current_dir()?,"exe":exe,"supported":session.known.load(std::sync::atomic::Ordering::SeqCst)});
    let path=folder.join(format!("{id}.json"));
    let temp=path.with_extension("tmp");
    fs::File::create_new(&temp)?.write_all(record.to_string().as_bytes())?;
    fs::rename(temp,&path)?;
    let reg=Registration(path);
    let source=Arc::downgrade(&session);
    thread::Builder::new().name("mobile".into()).spawn(move||server.run(source))?;
    Ok(reg)
}
