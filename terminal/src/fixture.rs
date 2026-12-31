//! Debug-only test program running inside a real ConPTY. Never starts a shell or AI.
use std::{env,io::{self,Write},path::PathBuf,sync::atomic::AtomicBool};
use windows_sys::Win32::System::Console::*;
use crate::pty;

fn draw(agent:&str,case:&str,line:&str) {
    let w=pty::dimensions().unwrap().X as usize;
    let rule="─".repeat(w);
    let (top,body,bottom,footer,offset)=match agent{
        "claude"=>(rule.clone(),format!("❯ {line}"),rule.clone(),"auto mode · shift+tab",2),
        "codex"=>(rule.clone(),format!("\x1b[97m›\x1b[0m {line}"),rule.clone(),"? for shortcuts",2),
        "gemini"=>(rule.clone(),format!("> {line}"),rule.clone(),"? for shortcuts    Gemini 4",2),
        _=>(format!(" ╭{}╮","─".repeat(w-4)),format!(" │ > {line}{}│"," ".repeat(w-7-crate::bridge::columns(line))),
            format!(" ╰{}╯","─".repeat(w-4)),"ask model",5)
    };
    let top=if case=="multiline"{"Existing local text".to_owned()}else{top};
    let header=if case=="changed" && !line.is_empty(){"Dialog changed"}else{"Welcome"};
    let hint=if case=="approval" && !line.is_empty() || case=="dialog"{"Approve changes? Press enter to confirm"}else{footer};
    let x=if matches!(case,"hint"|"erased") && !line.starts_with("Workbench"){offset}else{offset+crate::bridge::columns(line)};
    print!("\x1b[2J\x1b[H{header}\x1b[4;1H{top}\x1b[5;1H{body}\x1b[6;1H{bottom}\x1b[7;1H{hint}\x1b[5;{}H",x+1);
    io::stdout().flush().unwrap();
}
pub fn run(agent:&str)->io::Result<()>{
    let mode=match agent{"claude"|"kimi"=>0x208,"codex"=>0x298,"gemini"=>0x288,_=>return Err(io::ErrorKind::InvalidInput.into())};
    let case=env::var("WB_FIXTURE_TUI").unwrap();
    let home=PathBuf::from(env::var_os("WB_FIXTURE_HOME").unwrap());
    unsafe{
        assert_ne!(SetConsoleMode(GetStdHandle(STD_INPUT_HANDLE),mode),0);
        assert_ne!(SetConsoleMode(GetStdHandle(STD_OUTPUT_HANDLE),ENABLE_VIRTUAL_TERMINAL_PROCESSING|ENABLE_PROCESSED_OUTPUT|ENABLE_WRAP_AT_EOL_OUTPUT),0);
    }
    draw(agent,&case,match (case.as_str(),agent){
        ("local",_)=>"PC draft",
        ("hint"|"erased","claude")=>"Try \"local text\"",
        ("hint"|"erased","codex")=>"Ask Codex to do anything",
        _=>""
    });
    if case=="relay"{
        std::fs::write(home.join("relay-ready"),"1")?;
        let mut seen=Vec::new();
        let typing=AtomicBool::new(false);
        pty::keyboard(&typing,|bytes|{
            seen.extend_from_slice(bytes);
            if seen.contains(&13) || seen.len()>=128{
                let size=pty::dimensions().unwrap();
                let valid=seen=="Workbench 键盘\\test\x1b[D\x1b[A\x03\r".as_bytes();
                let result=format!("valid={valid} bytes={} arrow={} ctrl={} size={}x{}",seen.len(),seen.contains(&27),seen.contains(&3),size.X,size.Y);
                std::fs::write(home.join("relay-test"),result).unwrap();
                return false;
            }
            true
        });
        return Ok(());
    }
    let mut buf=String::new();
    let mut shown=false;
    let b=AtomicBool::new(false);
    pty::keyboard(&b,|data|{
        buf.push_str(&String::from_utf8_lossy(data));
        if buf.contains(['\r','\n']){
            std::fs::write(home.join("enter"),"1").unwrap();
            if case=="exit"{return false;}
        }
        if !shown && buf.contains("Workbench"){
            let words=if buf.contains("Test 17"){"Workbench Test 17"}else if buf.contains("测试 17"){"Workbench 测试 17"}else{return true;};
            let draft=if case=="mismatch"{"Different"}else{words};
            draw(agent,&case,draft);
            std::fs::write(home.join("paste"),"1").unwrap();
            shown=true;
            if case=="crash"{return false;}
        }
        true
    });
    Ok(())
}

pub fn relay()->io::Result<()>{
    use std::{thread,time::Duration};
    assert_eq!(env::var("WB_FIXTURE_TUI").as_deref(),Ok("relay"));
    let home=PathBuf::from(env::var_os("WB_FIXTURE_HOME").unwrap());
    let (terminal,mut send,mut read)=pty::create(COORD{X:90,Y:29})?;
    let pump=thread::spawn(move||io::copy(&mut read,&mut io::sink()));
    let child=terminal.spawn(&env::current_exe()?,&["claude".into()])?;
    for _ in 0..110{
        if home.join("relay-ready").is_file(){break;}
        if !child.alive(){break;}
        thread::sleep(Duration::from_millis(40));
    }
    assert!(home.join("relay-ready").is_file(),"fixture failed to start");
    terminal.resize(COORD{X:125,Y:37});
    thread::sleep(Duration::from_millis(650));
    for part in ["Workbench 键盘\\test","\x1b[D","\x1b[A","\x03","\r"]{
        send.write_all(part.as_bytes())?;
        thread::sleep(Duration::from_millis(95));
    }
    let done=child.wait(4700);
    drop(send);
    drop(terminal);
    let size=pump.join().unwrap()?;
    let result=std::fs::read_to_string(home.join("relay-test"))?;
    std::fs::write(home.join("final"),format!("desktop relay {result} emitted={size}, exit={done}"))?;
    assert!(done && size>100 && result.contains("valid=true") && result.contains("size=125x37"));
    Ok(())
}
