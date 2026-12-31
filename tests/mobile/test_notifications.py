"""Actual public AgentMessage event shape used for asynchronous notices and questions."""
import json
from test_review_trace import Demo, SID
from workbench.transcript import read_page
from workbench.sessions import _last


def notice(key,text,**fields):
    item=dict(type="AgentMessage",id=key,delivery="async",phase="final_answer",
              content=[{"type":"Text","text":text}])
    return {"type":"event_msg","timestamp":"2026-12-30T16:53:08.748Z",
            "payload":{"type":"item_completed","thread_id":SID,"turn_id":"first","item":dict(item,**fields)}}


def test_async_progress_in_history_and_preview_without_receipts(tmp_path):
    d=Demo(tmp_path)
    d.context("gpt-5.5")
    d.emit({"type":"response_item","payload":{"type":"function_call","name":"send_message_to_user_async",
            "arguments":json.dumps({"message":"DON'T SHOW RAW ARGS"}),"call_id":"call_a"}})
    assert not d.page("chat")["items"]
    msg="签到表已经生成。**请核对场地。**"
    item=notice("call_a",msg)
    d.emit(item)
    d.emit({"type":"response_item","payload":{"type":"function_call_output","call_id":"call_a","output":'{"accepted":true}'}})
    d.emit(item)
    d.emit(notice("other","NOT PUBLIC",delivery=None))
    for data in (d.page(),d.page("chat"),read_page(d.log,"codex",mode="chat")):
        assert [x["text"] for x in data["items"]]==[msg]
        assert data["items"][0]["who"]=="assistant" and data["items"][0]["notice"]
    assert d.page()["items"][0]["model"]=="gpt-5.5"
    assert _last("codex",[item])==msg
    assert d.page("terminal")["items"]==[]
    assert d.a.summary(d.row)["last_notice"]["text"]==msg


def test_questions_are_public_only_once_and_private_parts_stay_private(tmp_path):
    d=Demo(tmp_path)
    d.emit(notice("a","NOT PUBLIC",phase="analysis"))
    d.emit(notice("b","NOT PUBLIC",channel="thinking"))
    d.emit(notice("c","NOT PUBLIC",isMeta=True))
    q=notice("q","选一个\n- 左\n- 右",questions=[{"title":"选一个","options":["左","右"]}])
    q["payload"]["item"]["content"].append({"type":"Text","text":"NOT PUBLIC","thought":True})
    d.emit(q)
    d.emit(notice("d","请检查 token=confidential"))
    d.emit(notice("e","请检查 token=confidential"))
    page=d.page("chat")
    assert len(page["items"])==3
    assert "NOT PUBLIC" not in str(page) and "confidential" not in str(page)
    assert page["items"][0]["questions"]==[{"title":"选一个","options":["左","右"]}]
    assert d.page("chat",limit=1)["before"] and d.page("chat",before=d.page("chat",limit=1)["before"])["items"]==page["items"][:2]


def test_question_only_async_message_and_partial_answer_are_visible(tmp_path):
    d=Demo(tmp_path)
    d.emit(notice("q","",phase="partial_answer",questions=[
        dict(title="使用哪种连接？",options=["Wi-Fi","USB"]),
        dict(title="NOT PUBLIC",isSecret=True),dict(title="NOT PUBLIC",isSidechain=True)]))
    d.emit(notice("p","继续工作",phase="partial_answer"))
    assert [x["text"] for x in d.page("notice")["items"]]==["使用哪种连接？\n- Wi-Fi\n- USB","继续工作"]


def test_notice_filter_finds_older_action_even_after_many_replies(tmp_path):
    d=Demo(tmp_path)
    d.context("gpt-5.5")
    action="本周活动的签到表已经按场地整理。请核对同名球友的编号，再检查每个场地的总人数。原始报名表保留不变，可以对照核对。"
    d.emit(notice("action",action))
    for i in range(61):
        d.emit({"type":"response_item","payload":{"type":"message","role":"assistant",
                "content":[{"type":"output_text","text":f"状态 {i}"}]}})
    d.emit(notice("second","第二次提醒"))
    d.emit(notice("second","第二次提醒"))
    hidden=notice("private","private")
    hidden["payload"]["thread_id"]="someone-else"
    d.emit(hidden)
    assert not any(r["text"]==action for r in d.page()["items"])
    first=d.page("notice",limit=1)
    assert first["notice_count"]==2 and first["last_notice"]["id"]==first["items"][0]["id"]
    assert first["items"][0]["text"]=="第二次提醒"
    second=d.page("notice",before=first["before"],limit=1)
    assert second["items"][0]["text"]==action and not second["before"]
    assert d.a.summary(d.row)["notice_count"]==2
    assert [r["text"] for r in d.page("notice")["items"]]==[action,"第二次提醒"]
