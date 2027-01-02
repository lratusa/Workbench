//! Local owner of a newly started, interactive AI terminal. Does not use SendKeys,
//! the clipboard, a shell, OS hooks, a listening network port or an existing process.
#[cfg(debug_assertions)] mod fixture;
mod bridge;
mod channel;
mod pty;
mod screen;
use std::{env,path::PathBuf,io::{self,Read,Write},thread,time::Duration,process::{Command,Stdio},os::windows::process::CommandExt};
use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
#[cfg(debug_assertions)] use windows_sys::Win32::System::Console::COORD;
use std::sync::Arc;
struct Program {path:PathBuf, args:Vec<String>, supported:&'static str}
fn roots(home: &std::path::Path) -> Vec<PathBuf> {
    let roaming = env::var_os("APPDATA").map(PathBuf::from)
        .unwrap_or_else(|| home.join("AppData/Roaming"));
    let programs = env::var_os("ProgramFiles").map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\Program Files"));
    vec![roaming.join("npm"), programs.join("nodejs"), home.join("anaconda3")]
}
fn codex_program(node: &std::path::Path) -> Option<PathBuf> {
    let scoped = node.join("node_modules/@openai");
    ["codex/node_modules/@openai/codex-win32-x64", "codex-win32-x64", "codex"]
        .iter().map(|p| scoped.join(p).join("vendor/x86_64-pc-windows-msvc/bin/codex.exe"))
        .find(|p| p.is_file())
}
fn codex_root(app: &Program) -> Option<PathBuf> {
    let home = PathBuf::from(env::var_os("USERPROFILE")?);
    roots(&home).into_iter().find(|p|codex_program(p).as_ref()==Some(&app.path))
        .map(|p| p.join("node_modules/@openai/codex"))
}
const KIMI_STANDALONE:&str="2.12.0";
fn kimi_npm(prefixes: &[PathBuf]) -> Option<(PathBuf, Vec<String>)> {
    let script = "node_modules/@moonshot-ai/kimi-code/dist/main.mjs";
    let host = prefixes.iter().find(|p| p.join(script).is_file())?;
    let node = std::iter::once(host).chain(prefixes.iter()).map(|p| p.join("node.exe"))
        .find(|p| p.is_file())?;
    Some((node, vec![host.join(script).to_string_lossy().into_owned()]))
}
fn kimi_standalone_candidate(home: &std::path::Path, configured: Option<&std::ffi::OsStr>) -> Option<PathBuf> {
    match configured.filter(|value| !value.is_empty()) {
        Some(raw) => {
            let root = PathBuf::from(raw);
            root.is_absolute().then(|| root.join("bin/kimi.exe"))
        }
        None => Some(home.join(".kimi-code").join("bin/kimi.exe")),
    }
}
fn pick_kimi(standalone: Option<(PathBuf, String)>, npm: Option<(PathBuf, Vec<String>)>)
    -> Option<(PathBuf, Vec<String>, &'static str)> {
    if let Some((path, seen)) = standalone {
        if seen == KIMI_STANDALONE { return Some((path, vec![], KIMI_STANDALONE)); }
        if let Some((node, args)) = npm { return Some((node, args, "2.5.1")); }
        return Some((path, vec![], KIMI_STANDALONE));
    }
    npm.map(|(node, args)| (node, args, "2.5.1"))
}
fn program(name:&str)->io::Result<Program>{
    #[cfg(debug_assertions)]
    if env::var_os("WB_FIXTURE_TUI").is_some(){
        return Ok(Program{path:env::current_exe()?,args:vec!["--fixture-tui".into(),name.into()],supported:"1.0.0"});
    }
    let home=PathBuf::from(env::var_os("USERPROFILE").ok_or(io::ErrorKind::NotFound)?);
    let local=PathBuf::from(env::var_os("LOCALAPPDATA").ok_or(io::ErrorKind::NotFound)?);
    let prefixes = roots(&home);
    let (path,args,supported)=match name{
        "claude"=>{
            let path = std::iter::once(home.join(".local/bin/claude.exe"))
                .chain(prefixes.iter().map(|p|p.join("node_modules/@anthropic-ai/claude-code/bin/claude.exe")))
                .find(|p| p.is_file()).ok_or(io::ErrorKind::NotFound)?;
            (path,vec![],"2.1.358")
        },
        "codex"=>(prefixes.iter().find_map(|p| codex_program(p)).ok_or(io::ErrorKind::NotFound)?,vec![],"0.180.0"),
        "gemini"=>(local.join("agy/bin/agy.exe"),vec![],"1.6.6"),
        "kimi"=>{
            let standalone = kimi_standalone_candidate(&home, env::var_os("KIMI_CODE_HOME").as_deref());
            let found = standalone.filter(|path| path.is_file()).map(|path| {
                let probe = Program{path:path.clone(), args:vec![], supported:KIMI_STANDALONE};
                (path, version(&probe))
            });
            pick_kimi(found, kimi_npm(&prefixes)).ok_or(io::ErrorKind::NotFound)?
        },
        _=>return Err(io::ErrorKind::InvalidInput.into())
    };
    if !path.is_file() || !path.is_absolute() || args.iter().any(|arg|!std::path::Path::new(arg).is_file()) {return Err(io::ErrorKind::NotFound.into())}
    Ok(Program{path,args,supported})
}
fn version(app:&Program)->String{
    #[cfg(debug_assertions)]
    if env::var_os("WB_FIXTURE_TUI").is_some(){
        return if env::var_os("WB_FIXTURE_MISMATCH").is_some(){"2.0.0"}else{"1.0.0"}.into();
    }
    let mut c=match Command::new(&app.path).args(&app.args).arg("--version")
        .creation_flags(CREATE_NO_WINDOW).stdin(Stdio::null()).stderr(Stdio::null()).stdout(Stdio::piped()).spawn(){
        Ok(c)=>c,Err(_)=>return String::new()
    };
    for _ in 0..220{
        if let Ok(Some(exit))=c.try_wait(){
            if !exit.success(){return String::new();}
            let mut s=String::new();
            if let Some(out)=c.stdout.take(){let _=out.take(512).read_to_string(&mut s);}
            let s=s.trim();
            let raw=match app.path.file_stem().and_then(|v|v.to_str()){
                Some("claude")=>s.strip_suffix(" (Claude Code)"),
                Some("codex")=>s.strip_prefix("codex-cli "),
                Some("node"|"agy"|"kimi")=>Some(s),
                _=>None,
            };
            return raw.filter(|v|v.len()<=40 && v.split('.').count()==3 &&
                v.split('.').all(|part|!part.is_empty() && part.chars().all(|c|c.is_ascii_digit())))
                .unwrap_or("").to_owned();
        }
        thread::sleep(Duration::from_millis(25));
    }
    let _=c.kill();let _=c.wait();String::new()
}
fn guard(pid:u32,agent:&str,expect:&str)->io::Result<String>{
    let mut handle=Command::new(env::current_exe()?).args(["--guard",&pid.to_string(),agent]).creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()?;
    if let Some(mut stdin)=handle.stdin.take(){stdin.write_all(expect.as_bytes())?;}
    for _ in 0..210{
        if let Some(status)=handle.try_wait()?{
            if !status.success(){break;}
            let mut out=String::new();
            if let Some(stdout)=handle.stdout.take(){stdout.take(2000).read_to_string(&mut out)?;}
            return Ok(out);
        }
        thread::sleep(Duration::from_millis(8));
    }
    let _=handle.kill();let _=handle.wait();
    Err(io::ErrorKind::TimedOut.into())
}
#[cfg(debug_assertions)]
fn examine(name:&str)->io::Result<()>{
    let app=program(name)?;
    let mut log=std::fs::File::create(env::var_os("TERMINAL_TEST_REPORT").ok_or(io::ErrorKind::NotFound)?)?;
    writeln!(log,"{} {} supported {}",name,version(&app),app.supported)?;
    let _raw=pty::Modes::take()?;
    let (console,send,mut output)=pty::create(COORD{X:91,Y:34})?;
    let pump=thread::spawn(move||io::copy(&mut output,&mut io::sink()));
    let child=console.spawn(&app.path,&app.args)?;
    for ms in [1250,2600,4600]{
        thread::sleep(Duration::from_millis(ms));
        if !child.alive(){writeln!(log,"exited {}",child.code())?;break;}
        writeln!(log,"{} {}",guard(child.pid,name,"").unwrap_or_default(),guard(child.pid,"sketch","").unwrap_or_default())?;
    }
    let mut send=send;
    writeln!(log,"BEFORE {}",guard(child.pid,"sketch","").unwrap_or_default())?;
    let initial=guard(child.pid,name,"").unwrap_or_default();
    if initial.starts_with("ready/") || initial.starts_with("hint/"){
        let sample="Workbench 测试 17";
        send.write_all(format!("\x1b[200~{sample}\x1b[201~").as_bytes())?;
        thread::sleep(Duration::from_millis(650));
        writeln!(log,"DRAFT-ONLY {} {} {}",guard(child.pid,name,"").unwrap_or_default(),guard(child.pid,name,sample).unwrap_or_default(),guard(child.pid,"sketch","").unwrap_or_default())?;
    }
    drop(send);drop(console);
    if let Ok(Ok(n))=pump.join(){writeln!(log,"pty bytes {n}")?;}
    writeln!(log,"child closed {}",child.wait(3000))?;
    Ok(())
}
type Package=Vec<(PathBuf,u64,std::time::SystemTime)>;
fn fingerprint(app:&Program)->Option<Package>{
    #[cfg(debug_assertions)]
    if env::var("WB_FIXTURE_TUI").as_deref()==Ok("replace"){
        let p=directory().ok()?.join("package-stamp");
        let m=p.metadata().ok()?;
        return Some(vec![(p,m.len(),m.modified().ok()?)])
    }
    let mut paths=vec![app.path.clone()];
    for f in &app.args{
        let entry=PathBuf::from(f);
        if f.ends_with("main.mjs"){paths.push(entry.parent()?.parent()?.join("package.json"));}
        paths.push(entry);
    }
    if app.path.ends_with("codex.exe"){
        let root=codex_root(app)?;
        paths.push(root.join("package.json"));
        paths.push(root.join("bin/codex.js"));
    }
    paths.into_iter().map(|path|{let m=path.metadata().ok()?;Some((path,m.len(),m.modified().ok()?))}).collect()
}
fn npm_environment(app: &Program){
    if let Some(root)=codex_root(app){
        env::set_var("CODEX_MANAGED_PACKAGE_ROOT",root);
        for name in ["CODEX_MANAGED_BY_BUN","CODEX_MANAGED_BY_PNPM","CODEX_MANAGED_BY_VITE_PLUS","OSC7577_TOKEN","PROGRAM_RESUME_TOKEN"]{env::remove_var(name);}
        env::set_var("CODEX_MANAGED_BY_NPM","1");
    }
}
fn directory()->io::Result<PathBuf>{
    #[cfg(debug_assertions)]
    if let Some(dir)=env::var_os("WB_FIXTURE_HOME"){return Ok(dir.into());}
    let exe=env::current_exe()?;
    Ok(exe.parent().and_then(|p|p.parent()).ok_or(io::ErrorKind::NotFound)?
        .join("native"))
}

fn interactive(agent:&str)->io::Result<i32>{
    let app=program(agent)?;
    if agent=="codex"{npm_environment(&app);}
    let folder=directory()?;
    let _modes=pty::Modes::take()?;
    let mut title=pty::Caption::capture();
    let mut size=pty::dimensions().ok_or(io::ErrorKind::NotConnected)?;
    let (console,send,output)=pty::create(size)?;
    let activity=Arc::new(bridge::Activity::new());
    let track=activity.clone();
    let pump=thread::spawn(move||pty::forward(output,track));
    let before=fingerprint(&app);
    let child=console.spawn(&app.path,&app.args)?;
    let session=Arc::new(bridge::Session::new(agent.into(),false,child,send,activity,before.clone().unwrap_or_default()));
    let target=Arc::downgrade(&session);
    let typing=session.typing.clone();
    let _keyboard=thread::spawn(move||pty::keyboard(&typing,|data|target.upgrade().is_some_and(|s|s.local(data))));
    #[cfg(debug_assertions)]
    if env::var("WB_FIXTURE_TUI").as_deref()==Ok("hint"){session.local(b"Try text");}
    #[cfg(debug_assertions)]
    if env::var("WB_FIXTURE_TUI").as_deref()==Ok("erased"){session.local(b"abc\x7f\x7f\x7f");}
    let current=version(&app);
    let known=current==app.supported && before.is_some() && before==fingerprint(&app);
    #[cfg(debug_assertions)]
    let known=known || (env::var_os("WB_FIXTURE_TUI").is_some() && current==app.supported);
    session.known.store(known,std::sync::atomic::Ordering::SeqCst);
    // A failed registration must never make the desktop CLI unusable.
    let mut reg=channel::register(session.clone(),&folder,&current,&app.path).ok();
    let mut retry_after=bridge::tick()+2000;
    let mut retries=0;
    let mut read_only=!known;
    if let Some(entry)=&reg{
        let label=entry.caption(agent);
        title.label(if known{label}else{format!("{label} · 手机只读")});
    }else{
        title.label(format!("{agent} · 仅电脑"));
    }
    let mut last_label=bridge::tick();
    let mut last_frame=session.output.serial.load(std::sync::atomic::Ordering::SeqCst);
    while !session.child.wait(200){
        if reg.is_none() && retries<3 && bridge::tick()>=retry_after{
            retries+=1;
            retry_after=bridge::tick()+if retries==1{8000}else{50000};
            reg=channel::register(session.clone(),&folder,&current,&app.path).ok();
            if let Some(entry)=&reg{
                let label=entry.caption(agent);
                title.label(if known{label}else{format!("{label} · 手机只读")});
            }
        }
        if !read_only && !session.known.load(std::sync::atomic::Ordering::SeqCst){
            read_only=true;
            if let Some(entry)=&reg{title.label(format!("{} · 手机只读",entry.caption(agent)));}
        }
        let current_frame=session.output.serial.load(std::sync::atomic::Ordering::SeqCst);
        if current_frame!=last_frame && bridge::tick().saturating_sub(last_label)>1200{
            title.refresh();last_label=bridge::tick();last_frame=current_frame;
        }
        #[cfg(debug_assertions)]
        if env::var_os("WB_FIXTURE_HOME").is_some() && folder.join("stop").is_file(){break;}
        #[cfg(debug_assertions)]
        if env::var("WB_FIXTURE_TUI").as_deref()==Ok("type") && folder.join("paste").is_file(){
            session.input.event();
        }
        if let Some(next)=pty::dimensions(){
            if size.X!=next.X || size.Y!=next.Y{
                session.input.event();console.resize(next);size=next;
            }
        }
    }
    drop(reg);
    session.known.store(false,std::sync::atomic::Ordering::SeqCst);
    let result=session.child.code() as i32;
    drop(session);
    drop(console);
    for _ in 0..100{
        if pump.is_finished(){break;}
        thread::sleep(Duration::from_millis(10));
    }
    if pump.is_finished(){let _=pump.join();pty::reset();}
    Ok(result)
}
fn doctor(){
    for agent in ["claude","codex","gemini","kimi"]{
        if let Ok(app)=program(agent){
            let v=version(&app);
            let status=if v==app.supported{"verified"}else{"PC only / unverified build"};
            println!("{agent:8} {v:12} {status} (adapter {})",app.supported);
        }else{println!("{agent:8} not found");}
    }
}
fn run()->io::Result<()>{
    let a:Vec<_>=env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("--doctor") if a.len()==2=>doctor(),
        Some(name@("claude"|"codex"|"gemini"|"kimi")) if a.len()==2=>{
            let exit=interactive(name)?;
            std::process::exit(exit);
        }
        Some("--guard") if a.len()==4=>screen::inspect(a[2].parse().map_err(|_|io::ErrorKind::InvalidInput)?,&a[3]),
        #[cfg(debug_assertions)]
        Some("--examine") if a.len()==3=>examine(&a[2])?,
        #[cfg(debug_assertions)]
        Some("--fixture-tui") if a.len()==3=>fixture::run(&a[2])?,
        #[cfg(debug_assertions)]
        Some("--test-relay") if a.len()==2=>fixture::relay()?,
        _=>return Err(io::ErrorKind::InvalidInput.into())
    }
    Ok(())
}
fn main(){
    if let Err(e)=run(){eprintln!("Workbench: {e}");std::process::exit(70);}
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn kimi_takes_the_standalone_cli_only_when_its_version_matches(){
        let npm=Some((PathBuf::from("node.exe"),vec!["main.mjs".into()]));
        let (path,args,supported)=pick_kimi(Some((PathBuf::from("kimi.exe"),"2.12.0".into())),npm.clone()).unwrap();
        assert_eq!(path,PathBuf::from("kimi.exe"));assert!(args.is_empty());assert_eq!(supported,"2.12.0");
        let (path,args,supported)=pick_kimi(Some((PathBuf::from("kimi.exe"),"0.42.0".into())),npm).unwrap();
        assert_eq!(path,PathBuf::from("node.exe"));assert_eq!(args,vec!["main.mjs".to_string()]);assert_eq!(supported,"2.5.1");
        let (path,_,supported)=pick_kimi(Some((PathBuf::from("kimi.exe"),"0.42.0".into())),None).unwrap();
        assert_eq!((path.as_path(),supported),(std::path::Path::new("kimi.exe"),"2.12.0"));
        let (path,_,supported)=pick_kimi(None,Some((PathBuf::from("node.exe"),vec!["main.mjs".into()]))).unwrap();
        assert_eq!((path.as_path(),supported),(std::path::Path::new("node.exe"),"2.5.1"));
        assert!(pick_kimi(None,None).is_none());
    }
    #[test]
    fn kimi_standalone_ignores_a_relative_kimi_code_home(){
        use std::ffi::OsStr;
        let home=std::path::Path::new(r"C:\Users\a");
        let default=Some(home.join(".kimi-code").join("bin/kimi.exe"));
        assert_eq!(kimi_standalone_candidate(home,None),default);
        assert_eq!(kimi_standalone_candidate(home,Some(OsStr::new(""))),default);
        assert_eq!(kimi_standalone_candidate(home,Some(OsStr::new("relative"))),None);
        assert_eq!(kimi_standalone_candidate(home,Some(OsStr::new(r"D:\kimi"))),
            Some(PathBuf::from(r"D:\kimi\bin\kimi.exe")));
    }
}
