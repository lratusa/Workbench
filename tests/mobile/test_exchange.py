"""Real uploads and downloads bound to existing Workbench destinations."""
from io import BytesIO
from pathlib import Path
import os
import sys
import re
import json

from PIL import Image

from test_controls import running_thread, job, wait_for
from test_project_access import phone, ticket, SID
from test_native import use
from workbench import codex_live,agents


def picture():
    out=BytesIO()
    Image.new("RGB",(16,21),"#138578").save(out,"PNG")
    return out.getvalue()


def upload(phone,name,data):
    r=phone.post("/api/uploads",params={"name":name},content=data)
    assert r.status_code==200
    return r.json()["id"]


def transfer(phone,url,*ids):
    d=phone.get(url).json()
    assert d.get("can_files"),d.get("title")
    spec=dict(version=d["version"],ticket=ticket(),attachments=list(ids))
    r=phone.post(url+"/files",json=spec)
    assert r.status_code==200,r.text
    assert phone.post(url+"/files",json=spec).json()==r.json()
    return r.json()


def test_existing_readonly_claude_has_session_inbox_no_second_writer(phone):
    url="/api/pc/"+SID
    png=picture()
    first=upload(phone,"手机截图.png",png)
    second=upload(phone,"../report.pdf",b"sample pdf")
    data=transfer(phone,url,first,second)
    assert data["status"]=="stored"
    assert not phone.built and not phone.jobs.list()
    info=phone.get(url).json()
    assert info["can_send"] is False
    assert re.fullmatch(r"\.wb-inbox/[a-f0-9]{16}",data["reference"])
    dest=Path(info["cwd"])/data["reference"]
    assert dest.is_dir()
    assert (dest/"手机截图.png").read_bytes()==png
    assert (dest/"report.pdf").read_bytes()==b"sample pdf"
    assert (dest.parent/".gitignore").read_text("ascii").strip()=="*"
    only=next(item for item in info["shared_files"] if item["name"]=="手机截图.png")
    path=url+"/files/"+only["id"]
    response=phone.get(path)
    assert response.content==png and "attachment" in response.headers["content-disposition"]
    assert phone.get(path+"?view=true").headers["content-type"]=="image/png"
    assert "inline" in phone.get(path+"?view=true").headers["content-disposition"]
    assert phone.get(path+"?thumb=1").headers["content-type"]=="image/jpeg"
    phone.cookies.clear()
    assert phone.get(path).status_code==401
    assert phone.post(url+"/files",json={}).status_code==401


def test_send_files_to_running_codex_and_reject_cross_session_ids(phone,tmp_path,monkeypatch):
    row,url=running_thread(phone,tmp_path)
    sent=[]
    def live(sid,cwd,**args):
        if not args:
            return "00000000-0000-4000-8000-000000000011"
        sent.append(args)
        return "steered"
    monkeypatch.setattr(codex_live,"live_turn",live,raising=False)
    data=transfer(phone,url,upload(phone,"q.png",picture()),upload(phone,"notes.txt",b"test"))
    d=phone.get(url).json()
    only=d["shared_files"][0]
    assert phone.get("/api/pc/"+SID+"/files/"+only["id"]).status_code==404
    msg=dict(ticket=ticket(),version=d["version"],action="steer",turn_token=d["turn_token"],
             bundle=data["bundle"],text="请查看图和文件")
    assert phone.post(url,json=dict(msg,bundle="0"*16)).status_code in (400,409)
    assert phone.post(url,json=msg).json()["status"]=="steered"
    assert phone.post(url,json=msg).json()["status"]=="steered"
    assert len(sent)==1 and data["reference"] in sent[0]["text"]
    assert [Path(f).name for f in sent[0]["images"]]==["q.png"]
    assert not phone.built


def test_invalid_receiver_or_disguised_file_cannot_leak_or_inline(phone):
    url="/api/pc/"+SID
    existing=upload(phone,"image.png",b"<html><script>alert(1)</script>")
    msg=dict(attachments=[existing],version="expired",ticket=ticket())
    assert phone.post(url+"/files",json=msg).status_code==409
    assert phone.post(url+"/files",json=dict(msg,path="C:\\",ticket=ticket())).status_code==422
    data=transfer(phone,url,existing)
    file=phone.get(url).json()["shared_files"][0]
    assert not file["image"]
    response=phone.get(url+"/files/"+file["id"]+"?view=true")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["content-type"]=="application/octet-stream"
    assert not phone.built
    desktop=Path(phone.get(url).json()["cwd"])/data["reference"]
    (desktop/"image.png").write_bytes(b"changed by another process")
    assert phone.get(url+"/files/"+file["id"]).status_code==404


def test_busy_native_receives_files_without_simulating_input(phone):
    reg=use(phone.desk)
    url="/api/pc/native-"+"b"*32
    out=transfer(phone,url,upload(phone,"数据表 1.xlsx",b"sample"))
    assert out["status"]=="stored" and not reg.events
    reg.states["b"*32]="ready"
    d=phone.get(url).json()
    r=phone.post(url,json=dict(ticket=ticket(),text="请看",bundle=out["bundle"],version=d["input_token"]))
    assert r.json()["status"]=="submitted"
    assert len(reg.events)==1 and out["reference"] in reg.events[0][2]


def test_managed_queue_with_files_and_image_download(job):
    phone,url,jid=job
    d=phone.get(url).json()
    assert d.get("can_files")
    png=picture()
    msg=dict(ticket=ticket(),text="分析",attachments=[upload(phone,"photo.png",png)],version=d["version"])
    assert phone.post(url,json=msg).json()["status"]=="accepted"
    assert phone.post(url,json=msg).json()["status"]=="accepted"
    root=phone.desk.settings.data_dir/"jobs"/jid
    assert (root/"inbox/photo.png").read_bytes()==png
    assert len(phone.jobs.pc_job(jid)["waiting"])==1
    (root/"files/result.png").write_bytes(png)
    assert phone.get("/api/jobs/"+jid+"/files/result.png").content==png


def test_duplicate_attachment_names_no_overwrite_or_extra_message(phone):
    url="/api/pc/"+SID
    out=transfer(phone,url,upload(phone,"a.txt",b"one"),upload(phone,"a.txt",b"two"))
    items=phone.get(url).json()["shared_files"]
    assert len(items)==2 and {f["name"] for f in items}=={"a.txt","a-2.txt"}
    assert {phone.get(url+"/files/"+f["id"]).content for f in items}=={b"one",b"two"}
    assert not phone.jobs.list()
