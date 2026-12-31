"""Directory drops for a verified existing conversation. A file never triggers a CLI by itself."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import warnings
from contextlib import closing
from collections import OrderedDict
from urllib.parse import unquote
from functools import lru_cache

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps

from .errors import JobError


def plain(path):
    return not (path.is_symlink() or path.is_junction() or
                getattr(path.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def checked_folder(root,folder):
    try:
        if not folder:
            return None
        path,base=Path(folder),Path(root).resolve()
        if not path.is_absolute() or not path.is_dir():
            return None
        relative=path.relative_to(base)
        if not relative.parts or ".." in relative.parts:
            return None
        current=base
        for part in relative.parts:
            current/=part
            if not plain(current):
                return None
        if path.resolve(strict=True)!=current:
            return None
        return current
    except (ValueError,OSError,RuntimeError):
        return None


def stamp(path):
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or not plain(path):
        raise OSError("Invalid file")
    return f"{st.st_ino}-{st.st_size}-{st.st_mtime_ns}",st.st_size


@lru_cache(maxsize=256)
def image_type(path,version):
    if path.suffix.lower() not in (".png",".jpg",".jpeg",".webp",".gif",".bmp"):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error",Image.DecompressionBombWarning)
            with Image.open(path,formats=["JPEG","PNG","GIF","WEBP","BMP"]) as pic:
                if pic.width*pic.height>36_000_000:
                    return None
                mime=Image.MIME.get(pic.format)
                pic.verify()
                return mime
    except (OSError,ValueError,SyntaxError,Image.DecompressionBombError,Image.DecompressionBombWarning):
        return None


def response(path, file_stamp, *, view, thumb):
    mime=image_type(path,file_stamp)
    if thumb and mime:
        try:
            with Image.open(path) as pic:
                pic.thumbnail((420,420))
                data=io.BytesIO()
                ImageOps.exif_transpose(pic).convert("RGB").save(data,"JPEG",quality=83)
                return Response(data.getvalue(),media_type="image/jpeg")
        except (ValueError,OSError):
            raise HTTPException(404,"图片暂时无法预览。") from None
    return FileResponse(path,filename=path.name,media_type=mime or "application/octet-stream",
                        content_disposition_type="inline" if mime and view else "attachment")


class Exchange:
    """Only allow original transfers with a matching target and unchanged identity."""
    def __init__(self,store,uploads):
        self.published=OrderedDict()
        self.path=store/"pc-files.sqlite"
        self.uploads=uploads
        self.lock=threading.Lock()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY, receiver TEXT NOT NULL, bundle TEXT NOT NULL, name TEXT NOT NULL,
                fingerprint TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_recipient ON files(receiver,bundle)")

    @staticmethod
    def owner(target,version,folder):
        return hashlib.sha256((target+"|"+version+"|"+str(folder)).encode()).hexdigest()

    def store(self,target,version,folder,ids):
        with self.lock:
            drop=folder/".wb-inbox"
            bundle=secrets.token_hex(8)
            try:
                if not drop.exists():
                    drop.mkdir()
                    with (drop/".gitignore").open("x",encoding="ascii") as ignore:
                        ignore.write("*\n")
                if (not drop.is_dir() or not plain(drop) or not plain(drop/".gitignore")
                        or (drop/".gitignore").stat().st_size>128
                        or (drop/".gitignore").read_bytes().strip()!=b"*"):
                    raise JobError("项目内已有同名目录，未覆盖。")
                destination=drop/bundle
                destination.mkdir()
            except OSError:
                raise JobError("无法在这个项目中新建收件箱，文件未投递。") from None
            receiver=self.owner(target,version,folder)
            try:
                files=self.uploads.take(ids,destination)
            except JobError:
                destination.rmdir()
                raise
            with closing(sqlite3.connect(self.path)) as db,db:
                for file in files:
                    path=destination/file["name"]
                    db.execute("INSERT INTO files VALUES (?,?,?,?,?)",
                               (secrets.token_hex(12),receiver,bundle,path.name,stamp(path)[0]))
            return {"key":target,"status":"stored","bundle":bundle,"reference":".wb-inbox/"+bundle,
                    "count":len(files)}

    def _resolve(self,receiver,folder,*,bundle=None,file_id=None):
        query="SELECT id,bundle,name,fingerprint FROM files WHERE receiver=?"
        args=[receiver]
        if bundle:
            query+=" AND bundle=?"
            args.append(bundle)
        if file_id:
            query+=" AND id=?"
            args.append(file_id)
        with closing(sqlite3.connect(self.path)) as db:
            rows=db.execute(query+" ORDER BY rowid DESC LIMIT 60",args).fetchall()
        for fid,group,name,expected in rows:
            if not re.fullmatch(r"[a-f0-9]{16}",group) or Path(name).name!=name or ":" in name:
                continue
            base=folder/".wb-inbox"
            path=base/group/name
            try:
                if not plain(base) or not plain(path.parent) or path.resolve().parent!=base/group:
                    raise OSError()
                actual,size=stamp(path)
                if actual!=expected:
                    raise OSError()
                yield path,{"id":fid,"name":name,"bundle":group,"size":size,
                            "image":bool(image_type(path,actual))},actual
            except (OSError,RuntimeError):
                if bundle:
                    raise JobError("附件已移动或修改，请重新选择文件。") from None

    def list(self,target,version,folder):
        return [info for _,info,_ in self._resolve(self.owner(target,version,folder),folder)]

    @staticmethod
    def _photo(folder,raw):
        # Only explicit local image links in a public assistant reply.
        # Reject UNC, device names, streams, dot folders and linked paths.
        name=unquote(raw).replace("\\","/").strip()
        if name.lower().startswith("file:///"):
            name=name[8:]
        if name.startswith("/") or re.search(r"[\x00-\x1f?#*<>|]",name):
            raise ValueError()
        path=Path(name)
        if path.drive and not path.is_absolute():
            raise ValueError()
        relative=path.relative_to(folder) if path.is_absolute() else path
        if not relative.parts or len(relative.parts)>20:
            raise ValueError()
        path=folder
        for part in relative.parts:
            if part.startswith(".") or part.rstrip(" .")!=part or ":" in part or Path(part).is_reserved():
                raise ValueError()
            path=path/part
            if not plain(path):
                raise ValueError()
        fingerprint,size=stamp(path)
        if path.resolve(strict=True)!=path or size>64*1024*1024 or not image_type(path,fingerprint):
            raise ValueError()
        return path,fingerprint,size

    def pictures(self,target,version,folder,items):
        links={}
        receiver=self.owner(target,version,folder)
        attempts=0
        for item in reversed(items):
            if item.get("kind")!="chat" or item.get("who")!="assistant":
                continue
            for match in re.finditer(r"(?i)(?:\]\(\s*<?|[\x60])([^\n\r<>?\x60]{1,512}?\.(?:png|webp|jpe?g|gif|bmp))>?(?:\)|[\x60])",
                                     item.get("text") or ""):
                attempts+=1
                if attempts>48:
                    return list(links.values())
                try:
                    path,tag,size=self._photo(folder,match[1])
                except (OSError,ValueError,RuntimeError):
                    continue
                key=hashlib.sha256((receiver+str(path)+tag).encode()).hexdigest()[:32]
                links[key]=dict(name=path.name,size=size,id=key,image=True,picture=True,event=item["id"])
                with self.lock:
                    self.published[key]=(receiver,str(path.relative_to(folder)),tag)
                    self.published.move_to_end(key)
                    while len(self.published)>2048:
                        self.published.popitem(last=False)
        return list(links.values())

    def picture(self,target,version,folder,identifier,view,thumb):
        with self.lock:
            saved=self.published.get(identifier)
        if saved and saved[0]==self.owner(target,version,folder):
            try:
                path,tag,_=self._photo(folder,saved[1].replace("%","%25"))
                if tag==saved[2]:
                    return response(path,tag,view=view,thumb=thumb)
            except (OSError,ValueError,RuntimeError):
                pass
        raise HTTPException(404,"图片已变化或不属于此会话，请刷新。")

    def download(self,target,version,folder,file_id,view,thumb):
        if not re.fullmatch(r"[a-f0-9]{24}",file_id):
            raise HTTPException(404,"无此附件。")
        found=next(self._resolve(self.owner(target,version,folder),folder,file_id=file_id),None)
        if not found:
            raise HTTPException(404,"文件不存在或已变化。")
        return response(found[0],found[2],view=view,thumb=thumb)

    def message(self,target,version,folder,bundle,text,*,native=False):
        rows=list(self._resolve(self.owner(target,version,folder),folder,bundle=bundle))
        if not rows:
            raise JobError("该批附件不属于当前会话。")
        ref=".wb-inbox/"+bundle
        if native:
            return text+" "+ref,[]
        pictures=[str(path) for path,info,_ in reversed(rows) if info["image"]]
        return text+"\n\n手机发来的文件在当前目录的 "+ref+"/，共 "+str(len(rows))+" 个。",pictures
