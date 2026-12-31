"""Question status follows the originating prompt, never a later arbitrary chat."""
import json
from test_notifications import notice
from test_review_trace import Demo, SID
from workbench.activity import Activity


def ask(key="a",title="选一个？"):
    return notice(key,"",questions=[{"title":title,"options":["甲","乙"]}])


def answer(key="a",i=0,title="选一个？",text="甲",tool="request_user_input_async"):
    return {"question":title,"answer":text,"questionItemId":json.dumps([tool,key,i])}


def reply(*answers,event=False,sid=SID,**flags):
    text="<send_user_message_question_reply>\n"+json.dumps(answers,ensure_ascii=False)+"\n</send_user_message_question_reply>"
    if event:
        return {"type":"event_msg","payload":{"type":"item_completed","thread_id":sid,
                "item":{"type":"UserMessage","content":[dict(type="text",text=text,**flags)]}}}
    return {"type":"response_item","payload":{"type":"message","role":"user","thread_id":sid,
            "content":[dict(type="input_text",text=text,**flags)]}}


def test_choice_and_free_text_stay_resolved_on_replay_and_restart(tmp_path):
    d=Demo(tmp_path)
    d.emit(ask("call_hidden"))
    d.emit({"type":"response_item","payload":{"type":"function_call_output","call_id":"call_hidden","output":'{"accepted":true}'}})
    d.emit({"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"先办另一件事"}]}})
    before=d.page("notice")
    assert before["pending_question_count"]==1 and before["items"][0]["question_state"]=="open"
    d.emit(reply(answer("call_hidden")))
    d.emit(reply(answer("call_hidden"),event=True))
    d.emit(ask("call_hidden_2"))
    d.emit(reply(answer("call_hidden_2",text="只给原会话的自由输入"),event=True))
    d.emit(ask("call_hidden_2"))
    for mode in ["notice","chat","all"]:
        data=d.page(mode)
        assert [it["question_state"] for it in data["items"] if it.get("questions")]==["answered","answered"]
        assert data["open_questions"]=={} and "last_notice" not in data
        assert data["notice_count"]==data["answered_notice_count"]==2
        assert not any(s in str(data) for s in ("call_hidden","questionItemId","只给原会话的自由输入"))
        assert d.a.summary(d.row)["pending_question_count"]==0
    assert before["items"][0]["question_state"]=="open"
    d.a=Activity(d.root,d.ss)
    assert d.page("notice")["answered_notice_count"]==2


def test_partial_only_closes_matching_slot_preserving_filtered_indices_and_paging(tmp_path):
    d=Demo(tmp_path)
    d.emit(notice("one","",questions=[{"title":"甲题"},{"title":"跳过","isSecret":True},{"title":"乙题"}]))
    d.emit(ask("two","甲题"))
    data=d.page("notice")
    one,two=(i["id"] for i in data["items"])
    assert data["open_questions"]=={one:[0,1],two:[0]}
    d.emit(reply(answer("one",2,"乙题"),answer("two",0,"甲题","其他")))
    data=d.page("notice",limit=1)
    assert data["items"][0]["question_state"]=="answered"
    assert data["pending_question_count"]==data["answered_notice_count"]==1
    assert data["open_questions"]=={one:[0]} and data["last_notice"]["id"]==one
    prior=d.page("notice",before=data["before"])
    assert prior["items"][0]["question_state"]=="partial"
    assert "跳过" not in str(prior)
    d.emit(reply(answer("one",0,"甲题")))
    assert d.page("notice")["open_questions"]=={}
    assert not d.a.summary(d.row).get("last_notice")


def test_unrelated_or_invalid_entries_do_not_clear_any_question(tmp_path):
    d=Demo(tmp_path)
    d.emit(reply(answer()))
    d.emit(ask())
    d.emit(ask("b"))
    for changes in [dict(key="c"),dict(i=True),dict(i=-1),dict(i=1),dict(title="其他"),
                    dict(tool="other"),dict(text="  ")]:
        d.emit(reply(answer(**changes)))
    for changes in [dict(thought=True),dict(isMeta=True),dict(isSidechain=True),dict(isSecret=True),dict(sid="foreign")]:
        for kind in [False,True]:
            d.emit(reply(answer(),event=kind,**changes))
    malformed=reply(answer())
    malformed["payload"]["content"][0]["text"]+=" 这只是一段示例"
    d.emit(malformed)
    d.emit(reply(dict(answer(),questionItemId="[")))
    d.emit({"type":"event_msg","payload":{"type":"task_complete"}})
    assert d.page()["pending_question_count"]==2
    d.emit(reply(answer()))
    assert d.page()["pending_question_count"]==1
    assert [i["question_state"] for i in d.page()["items"]]==["answered","open"]
    d.log.write_bytes(b"")
    d.emit(ask("a"))
    assert d.page()["pending_question_count"]==1 and d.page()["answered_notice_count"]==0


def test_same_length_rewrite_before_an_unchanged_tail_resets_the_answer_index(tmp_path):
    import os
    d=Demo(tmp_path)
    d.emit(ask("a","内容甲"))
    d.emit(notice("info","数据"*150))
    assert set(d.page("notice")["question_titles"].values())=={"内容甲"}
    before=d.log.read_bytes()
    meta=d.log.stat()
    after=before.replace("内容甲".encode(),"内容乙".encode())
    assert len(before)==len(after) and before[-128:]==after[-128:]
    d.log.write_bytes(after)
    os.utime(d.log,ns=(meta.st_atime_ns,meta.st_mtime_ns+2_000_000_000))
    assert set(d.page("notice")["question_titles"].values())=={"内容乙"}


def test_many_managed_questions_do_not_flush_active_full_transcripts(tmp_path):
    d=Demo(tmp_path)
    active=d.a._trace(d.row,d.log)
    first=d.a.managed(tmp_path,"sample",1)
    for n in range(2,75):
        d.a.managed(tmp_path,"sample",n)
    assert d.a._trace(d.row,d.log) is active
    assert d.a.managed(tmp_path,"sample",1) is first


def test_info_notices_are_preserved(tmp_path):
    d=Demo(tmp_path)
    d.emit(ask())
    d.emit(notice("info","普通提醒"))
    d.emit(reply(answer()))
    data=d.page("notice")
    assert data["last_notice"]["text"]=="普通提醒"
    assert data["notice_count"]==2 and data["answered_notice_count"]==1
    assert not data["pending_question_count"]
    assert "question_state" not in data["items"][-1]


def test_only_native_can_reply_by_number_and_all_requested_answers_must_be_present():
    import pytest
    from fastapi import HTTPException
    from workbench.question_state import require_reply
    qs=[{"title":"略过"},{"title":"一段\n很长的题目"},{"title":"还有内容？"}]
    valid="附加说明  第2题 第一项  第3题 别的答案"
    require_reply(valid,qs,[1,2],native=True)
    require_reply("还有内容？ 完整回答",qs,[2],native=True)
    for bad in ["第1题 第一项  第3题 乙","第2题   第3题 乙","第2题 甲  第3题 ","第3题 甲"]:
        with pytest.raises(HTTPException):
            require_reply(bad,qs,[1,2],native=True)
    with pytest.raises(HTTPException):
        require_reply(valid,qs,[1,2])
