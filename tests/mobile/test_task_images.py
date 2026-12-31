from pathlib import Path
import json
from test_project_access import SID, CLAUDE, phone
from test_exchange import picture


def test_phone_can_preview_a_local_file_without_a_network_upload(phone):
    policy=phone.get("/").headers["content-security-policy"]
    assert "img-src 'self' blob:;" in policy
    assert "script-src 'self';" in policy
    assert "connect-src 'self';" in policy


def test_project_photo_only_from_assistant_link_in_this_session(phone):
    folder=Path(phone.records[0]["cwd"])
    public=folder/"测试 图.png"
    public.write_bytes(picture())
    (folder/"fake.jpg").write_text("not an image","utf8")
    (folder/".private").mkdir()
    (folder/".private"/"h.png").write_bytes(picture())
    (folder/"unrelated.png").write_bytes(picture())
    (folder.parent/"outside.png").write_bytes(picture())
    path=phone.src._home/".claude/projects/P"/(CLAUDE+".jsonl")
    with path.open("a",encoding="utf8") as stream:
        for role,text in [("assistant","[图](测试%20图.png) ![图]("+public.as_posix()+") [坏](fake.jpg) [错](../outside.png) [隐藏](.private/h.png)"),
                          ("user","[另](unrelated.png)")]:
            stream.write(json.dumps(dict(type=role,message=dict(content=text)))+"\n")
    url="/api/pc/"+SID
    data=phone.get(url).json()
    assert [p["name"] for p in data["pictures"]]==[public.name]
    img=url+"/pictures/"+data["pictures"][0]["id"]
    assert phone.get(img).content==picture()
    assert phone.get(img+"?thumb=1").headers["content-type"]=="image/jpeg"
    assert phone.get(img.replace(SID,"claude-abc")).status_code==404
    public.write_text("changed","utf8")
    assert phone.get(img).status_code==404
