"""Link explicit phone answers to existing delivery receipts. Never store an answer here."""
from contextlib import closing
import hashlib
import json
import sqlite3
import time

from fastapi import HTTPException


def signature(*values):
    return hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()[:32]


def reply_token(group,questions,slots):
    # A reply prepared before another device answered even one sub-question is stale.
    return signature(group,questions,slots)


def require_reply(text,questions,slots,*,native=False):
    """Only a tagged, intact form can consume a question. Extra user text is allowed."""
    def matches(titles):
        rest=text
        for n,title in enumerate(titles):
            before,sep,rest=rest.partition(title+" ")
            if not sep or (n and not before.split("\n",1)[0].strip()):
                return False
        return bool(titles and rest.split("\n",1)[0].strip())
    if matches([questions[i]["title"] for i in slots]):
        return
    # Only a validated native target and current per-slot token can use
    # numbered answers. A long title cannot fit in the terminal's single line.
    if native and matches([f"第{i+1}题" for i in slots]):
        return
    raise HTTPException(409,"回复内容已变化，请重新打开这道题。")


def outdated():
    return HTTPException(409,"该问题已回复、已变化或正在提交。请刷新后核对，不要重复发送。")


class QuestionBook:
    def __init__(self,receipts):
        self.receipts=receipts
        with closing(sqlite3.connect(receipts.file)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS question_replies (
                scope TEXT, ref TEXT, ticket TEXT UNIQUE, PRIMARY KEY(scope,ref))""")

            # Old rows cover the entire group. Keep them intact on upgrade.
            db.execute("""CREATE TABLE IF NOT EXISTS question_parts (
                scope TEXT NOT NULL, ref TEXT NOT NULL, slot INTEGER NOT NULL,
                ticket TEXT NOT NULL, PRIMARY KEY(scope,ref,slot))""")
            db.execute("CREATE INDEX IF NOT EXISTS parts_ticket ON question_parts(ticket)")

    def claim(self,scope,ref,ticket,opened,expected,selected):
        # Recheck the entire form revision under the write lock, including
        # answers saved by other tabs/processes since the log snapshot.
        with closing(sqlite3.connect(self.receipts.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            params=(scope,ref)
            if db.execute("SELECT 1 FROM question_replies WHERE scope=? AND ref=?",params).fetchone():
                raise outdated()
            claimed={row[0] for row in db.execute("SELECT slot FROM question_parts WHERE scope=? AND ref=?",params)}
            if [i for i in opened if i not in claimed]!=expected:
                raise outdated()
            db.executemany("INSERT INTO question_parts VALUES (?,?,?,?)",
                           ((scope,ref,i,ticket) for i in selected))

    @staticmethod
    def release(db,ticket):
        db.execute("DELETE FROM question_parts WHERE ticket=?", (ticket,))
        db.execute("DELETE FROM question_replies WHERE ticket=?", (ticket,))

    def withdraw(self,job_id,turns,ticket):
        """Only a removed waiting item may release its own questions. Keep the ticket receipt."""
        with closing(sqlite3.connect(self.receipts.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            item=db.execute("""SELECT scope FROM question_parts WHERE ticket=?
                UNION ALL SELECT scope FROM question_replies WHERE ticket=? LIMIT 1""",(ticket,ticket)).fetchone()
            if item and any(item[0]==signature("codex",f"job-{job_id}:{n}") for n in range(turns,0,-1)):
                self.release(db,ticket)

    def states(self,scope,delivery=None):
        with closing(sqlite3.connect(self.receipts.file)) as db:
            rows=db.execute("""SELECT q.ref,q.slot,q.ticket,r.result,r.at,r.boot FROM (
                SELECT ref,slot,ticket FROM question_parts WHERE scope=?
                UNION ALL SELECT ref,-1,ticket FROM question_replies WHERE scope=?) q
                JOIN receipts r ON r.ticket=q.ticket""",(scope,scope)).fetchall()
        result={}
        for key,slot,ticket,raw,at,boot in rows:
            if raw:
                status=json.loads(raw).get("status")
                if status in ("accepted","redirecting","blocked"):
                    # Old jobs may lack per-turn tickets. Do not invent queue
                    # entries or confirmations if there is no delivery evidence.
                    state=(delivery or {}).get(ticket,"unconfirmed")
                else:
                    state={"steered":"replied","queued":"queued","submitted":"replied",
                           "draft":"draft"}.get(status,"unconfirmed")
            else:
                state="sending" if boot==self.receipts.boot and time.time()-at<60 else "unconfirmed"
            result.setdefault(key,{})[slot]=state
        return result
