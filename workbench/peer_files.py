"""Recover public exchanges from a narrowly defined CLI review hand-off.

Never run a command, import the recorded code, evaluate an expression, follow an arbitrary
file named in a prompt, or glob a project directory to guess which thread owns a review.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, replace
from pathlib import Path
import re
import stat

from .cli_models import fingerprint, label, matching_claude
from .transcript import clean

FOLDER = re.compile(r"codex_review_[0-9]{8}(?:_[0-9]{4,6})?")
REQUEST = re.compile(r"codex_(?:(?:neon|gemini)_)?[0-9]{1,6}(?:_[\w -]{1,80})?\.md")
CLAUDE = re.compile(r"claude_[0-9]{1,6}(?:_[\w -]{1,80})?\.md")
GEMINI = re.compile(r"(?:neon|gemini)_[0-9]{1,6}(?:_[\w -]{1,80})?\.md")
_UUID = re.compile(r"(?i)[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")
_BRIDGE = re.compile(r"(?ms)^[ \t]*@'[ \t]*\r?\n(.+?)\r?\n'@[ \t]*\|[ \t]*(?:py|python(?:\.exe)?)(?=[ \t])([^\r\n]*)\s*\Z")
_ROOT = re.compile(r"""(?im)(?:^|[;\n])\s*\$rv\s*=\s*(?:Join-Path\s+\(Get-Location\)\s+)?['"]\.cache[/\\](codex_review_\d{8}(?:_\d{4,6})?)['"]""")
_SAFE_LIMIT = 256 * 1024


def _val(node):
    if isinstance(node, ast.Constant) and isinstance(node.value,str):
        return node.value
    return ""


def _is(node, name):
    if "." in name:
        prefix, part=name.rsplit(".",1)
        return isinstance(node,ast.Attribute) and node.attr==part and _is(node.value,prefix)
    return isinstance(node,ast.Name) and node.id==name


def _argv(node,n):
    return (isinstance(node,ast.Subscript) and _is(node.value,"sys.argv") and
            isinstance(node.slice,ast.Constant) and node.slice.value==n)


def _filename(expr):
    if isinstance(expr,ast.BinOp) and isinstance(expr.op,ast.Div) and _is(expr.left,"rv"):
        return _val(expr.right)
    return ""


def _exe(node):
    if isinstance(node,ast.Call) and _is(node.func,"shutil.which") and node.args:
        return _val(node.args[0]).lower()
    return _val(node).lower()


def _flag(args, name):
    return args[args.index(name)+1] if name in args[:-1] else ""


def _direct_calls(node):
    if isinstance(node,ast.Call):
        yield node
    elif isinstance(node,(ast.Assign,ast.Expr)):
        yield from _direct_calls(node.value)


@dataclass(frozen=True)
class Pair:
    folder: str
    ask: str
    answer: str
    peer: str
    reviewer: str
    requested: str
    preview: bytes | None
    began: float
    ended: float
    preexisting: bool = False
    ask_hash: bytes | None = None
    reply_hash: bytes | None = None

    def _texts(self,root,project):
        question = get_text(root,project,self.folder,self.ask,self.began-(86400 if self.preexisting else 3),self.ended+2)
        answer = get_text(root,project,self.folder,self.answer,self.began-3,self.ended+3)
        if answer and self.preview and fingerprint(answer[:56])!=self.preview:
            answer=None
        return question,answer

    def bind(self,root,project):
        question,answer=self._texts(root,project)
        return replace(self,ask_hash=fingerprint(question) if question else None,
                       reply_hash=fingerprint(answer) if answer else None)

    def messages(self, root, project, logs):
        question,answer=self._texts(root,project)
        if not question or self.ask_hash!=fingerprint(question):
            question=None
        if not answer or self.reply_hash!=fingerprint(answer):
            answer=None
        info=label(self.requested,"requested")
        if self.peer=="claude" and answer:
            info=matching_claude(logs,self.reviewer,project,answer,self.ended) or info
        return question,answer,info


def _preview(output):
    if not isinstance(output,str):
        return None
    m=re.search(r"(?im)^(?:REPLY SAME SESSION True|review length \d+)\s*\n",output[:3500])
    if m:
        text=output[m.end():].replace("\r\n","\n").strip()
        if len(text)>=64:
            return fingerprint(text[:56])
    return None


def wrapped(script, output, began, ended):
    """A successful wrapper must bind an actual program, the input, subprocess and result file."""
    if (not isinstance(script,str) or len(script)>192*1024 or "codex_review_" not in script
            or "subprocess.run" not in script or "dest" not in script or "@" not in script):
        return None
    bridge=_BRIDGE.search(script)
    if not bridge or "@'" in script[:bridge.start()] or not ended or began>ended:
        return None
    prefix=script[:bridge.start()]
    roots=_ROOT.findall(prefix)
    short_cwd = re.match(r"""(?i)\s*Set-Location\s+-LiteralPath\s+['"][a-z0-9_ -]{1,100}['"]\s*\r?\n""",prefix)
    if len(roots)>1 or (not roots and not short_cwd):
        return None
    folder=roots[0] if roots else None
    try:
        tree=ast.parse(bridge[1])
    except (SyntaxError,ValueError,RecursionError,OverflowError):
        return None
    values={}
    request=""
    prompt_read=""
    wrote=False
    launched=None
    for stmt in tree.body:
        if isinstance(stmt,ast.Assign) and len(stmt.targets)==1 and isinstance(stmt.targets[0],ast.Name):
            key=stmt.targets[0].id
            value=stmt.value
            if key in ("dest","rv","cli","agy","args","cmd","id","req") and key in values:
                return None
            values[key]=value
            if key=="prompt":
                left=value
                while isinstance(left,ast.BinOp) and isinstance(left.op,ast.Add):
                    left=left.left
                if isinstance(left,ast.Call) and isinstance(left.func,ast.Attribute) and left.func.attr=="read_text":
                    prompt_read=_filename(left.func.value)
        # File operations must be statements, never comments or prompt fragments.
        nodes=[stmt]
        if isinstance(stmt,ast.If):
            nodes.extend(stmt.body)
        for st in nodes:
            if isinstance(st,ast.With):
                for cm in st.items:
                    call=cm.context_expr
                    if not isinstance(call,ast.Call) or not isinstance(call.func,ast.Attribute) or call.func.attr!="open":
                        continue
                    if not call.args or _val(call.args[0])!="x":
                        continue
                    writes=[n for line in st.body for n in _direct_calls(line)
                            if isinstance(n.func,ast.Attribute) and n.func.attr=="write" and
                            isinstance(cm.optional_vars,ast.Name) and _is(n.func.value,cm.optional_vars.id)]
                    if not writes:
                        continue
                    if _is(call.func.value,"dest") and launched and any(
                            isinstance(n,ast.Name) and n.id in ("answer","reply") for w in writes for n in ast.walk(w)):
                        wrote=True
                    elif any(isinstance(n,ast.Name) and n.id=="prompt" for w in writes for n in ast.walk(w)):
                        request=_filename(call.func.value)
            for call in _direct_calls(st):
                if _is(call.func,"req.write_text") and call.args and _is(call.args[0],"prompt"):
                    request=_filename(values.get("req"))
                if st is stmt and _is(call.func,"subprocess.run") and call.args:
                    if launched or not isinstance(call.args[0],ast.Name):
                        return None
                    opts=values.get(call.args[0].id)
                    if not isinstance(opts,ast.List) or not opts.elts:
                        return None
                    inputs=[v.value for v in call.keywords if v.arg=="input"]
                    if not (any(_is(e,"prompt") for e in opts.elts) or any(
                         isinstance(e,ast.Call) and _is(e.func,"prompt.encode") for e in inputs)):
                        return None
                    launched=opts.elts

    dest=_filename(values.get("dest"))
    ask=request or prompt_read
    base=values.get("rv")
    if (not launched or not wrote or not REQUEST.fullmatch(ask)
            or not isinstance(base,ast.Call) or not _is(base.func,"pathlib.Path") or not base.args):
        return None
    args=[_val(node) for node in launched]
    if "--output-format" in args and _flag(args,"--output-format")!="json":
        return None
    name=_exe(values.get("cli")) if _is(launched[0],"cli") else _exe(launched[0])
    reviewer=""
    if name in ("claude.exe","claude") and "-p" in args:
        if not CLAUDE.fullmatch(dest) or ask.startswith(("codex_neon_", "codex_gemini_")):
            return None
        literal=_val(base.args[0]).replace("\\","/")
        if not folder and short_cwd and literal.startswith("../.cache/"):
            folder=literal[len("../.cache/"):]
        changes=re.findall(r"(?im)(?:^|[;\n])\s*(?:Set-Location|cd|pushd|Push-Location)\b",prefix)
        if len(changes)!=int(bool(short_cwd)):
            return None
        if not folder or not FOLDER.fullmatch(folder) or literal!=("../" if short_cwd else "")+".cache/"+folder:
            return None
        peer="claude"
        if "--resume" in args[:-1]:
            expr=launched[args.index("--resume")+1]
            uid=_val(values.get("id")) if _is(expr,"id") else _val(expr)
            if _UUID.fullmatch(uid):
                reviewer=uid
    elif _is(launched[0],"agy") and "--print" in args:
        if (not folder or not GEMINI.fullmatch(dest) or not ask.startswith(("codex_neon_","codex_gemini_"))
                or not _argv(values.get("agy"),1) or not _argv(base.args[0],2)
                or not re.search(r"""(?im)^\s*\$agy\s*=\s*["'][^"'\r\n]*[/\\]agy\.exe["']""",prefix)
                or not re.search(r"""["']?\$agy["']?\s+["']?\$rv["']?""",bridge[2])):
            return None
        peer="gemini"
    else:
        return None
    return Pair(folder,ask,dest,peer,reviewer,_flag(args,"--model"),_preview(output),began,ended,not request)


def _indirect(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0) & 0x400)


def get_text(root, project, folder, name, earliest, latest):
    if (not project or not FOLDER.fullmatch(folder) or
            not any(rule.fullmatch(name) for rule in (REQUEST,CLAUDE,GEMINI))):
        return None
    try:
        root=Path(root)
        project=Path(project)
        if not root.is_absolute() or not project.is_absolute() or ".." in project.parts:
            return None
        relative=project.relative_to(root)
        if not relative.parts:
            return None
        parent=root
        for part in (*relative.parts,".cache",folder):
            parent=parent/part
            if _indirect(parent.lstat()):
                return None
        path=parent/name
        info=path.lstat()
        if (_indirect(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0<info.st_size<=_SAFE_LIMIT
                or not earliest<=info.st_mtime<=latest or path.resolve().parent!=parent.resolve()):
            return None
        import os
        with path.open("rb") as f:
            fileinfo=os.fstat(f.fileno())
            if not os.path.samestat(info,fileinfo) or fileinfo.st_nlink!=1:
                return None
            data=f.read(_SAFE_LIMIT+1)
            after=os.fstat(f.fileno())
        if len(data)!=info.st_size or after.st_mtime_ns!=info.st_mtime_ns:
            return None
        text=data.decode("utf-8-sig").replace("\r\n","\n").strip()
        if (not text or "\x00" in text or
                re.search(r'(?i)<(?:analysis|thinking|reasoning)\b|"(?:encrypted_content|thinking|reasoning)"\s*:|'
                          r'"(?:type|channel|phase)"\s*:\s*"(?:analysis|reasoning|thinking|system|developer)"',text)):
            return None
        return text
    except (OSError,ValueError,TypeError,RuntimeError):
        return None


# Earlier hand-offs used a shared review mailbox instead of a CLI subprocess. A filename,
# an mtime or a directory listing is not proof. Require the entire document in this thread.
_NOTES = re.compile(r"""(?<![\w.-])(?:claude|gemini|neon|codex)_\d{1,6}(?:_[\w-]{1,80})?\.md(?![\w.-])""")
_BOX = re.compile(r"""(?:^|[/\\'"\s=])\.cache[/\\](codex_review_\d{8}(?:_\d{4,6})?)(?=[/'"\\\s]|$)""")
_READER = re.compile(r"""(?im)(?:^|[;{}|])\s*(?:Get-Content|cat)\b|(?:^|\s)show\(|\.read_text\(""")
_WRITER = re.compile(r"(?i)\[System\.IO\.File\]::WriteAllText|\[IO\.File\]::WriteAllText|\bSet-Content\b")


@dataclass(frozen=True)
class FileMail:
    folder: str
    name: str
    incoming: bool
    at: float
    signature: bytes

    def text(self, root, project):
        current=get_text(root,project,self.folder,self.name,0,self.at+4)
        if current and fingerprint(current)==self.signature:
            return current
        return None


def added_mail(root, project, item, at):
    changes=item.get("changes")
    if not project or not at or item.get("status")!="completed" or not isinstance(changes,dict):
        return
    for destination, change in list(changes.items())[:40]:
        if (not isinstance(destination,str) or not isinstance(change,dict) or change.get("type")!="add"
                or not isinstance(change.get("content"),str)):
            continue
        path=Path(destination)
        if (not REQUEST.fullmatch(path.name) or path.parent.parent!=project/".cache"
                or not FOLDER.fullmatch(path.parent.name)):
            continue
        doc=get_text(root,project,path.parent.name,path.name,at-600,at+4)
        if doc and fingerprint(doc)==fingerprint(change["content"]):
            yield FileMail(path.parent.name,path.name,False,at,fingerprint(doc))


def command_mail(root,project,script,output,at):
    if (not project or not at or len(script)>192*1024 or "codex_review_" not in script or
            not isinstance(output,str) or len(output)>1024*1024 or
            ("subprocess.run" in script and "dest=" in script and ("claude.exe" in script or "agy.exe" in script))):
        return
    if ".md" not in script and ".md" not in output:
        return
    roots=set(_BOX.findall(script))
    if len(roots)!=1:
        return
    folder=roots.pop()
    reading=bool(_READER.search(script))
    writing=bool(_WRITER.search(script))
    if not (reading or writing):
        return
    script=script.replace("\r\n","\n")
    output=output.replace("\r\n","\n")
    for name in list(dict.fromkeys(_NOTES.findall(script+"\n"+output)))[:42]:
        incoming=bool(CLAUDE.fullmatch(name) or GEMINI.fullmatch(name))
        if incoming:
            if not reading:
                continue
        elif not (writing and REQUEST.fullmatch(name) and name in script):
            continue
        doc=get_text(root,project,folder,name,0 if incoming else at-600,at+4)
        if not doc or len(doc)<12:
            continue
        body=output if incoming else script
        if doc not in body:
            continue
        if not incoming and not re.search(r"""(?ms)@['"]\n\s*"""+re.escape(doc)+r"""\s*\n['"]@""",script):
            continue
        yield FileMail(folder,name,incoming,at,fingerprint(doc))
