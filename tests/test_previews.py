import http.server
import os
import threading
import time
import zipfile

import pytest
from PIL import Image

from workbench import previews
from workbench.errors import JobError
from workbench.previews import Previews, find_office


@pytest.fixture
def shown(tmp_path):
    return Previews(tmp_path / "data")


def pdf(path, pages=6, size=(300, 400)):
    sheets = [Image.new("RGB", size, (40 * n % 255, 90, 200)) for n in range(pages)]
    sheets[0].save(path, save_all=True, append_images=sheets[1:])
    return path


def test_pdf_pages_are_drawn_a_few_at_a_time(shown, tmp_path):
    file = pdf(tmp_path / "报告 最终.pdf")
    assert shown.count(file) == 6
    first = shown.page(file, 1)
    with Image.open(first) as picture:
        assert picture.format == "JPEG" and picture.width == 1600
    assert sorted(p.stem for p in first.parent.glob("*.jpg")) == ["1", "2", "3", "4"]
    assert shown.page(file, 6).exists()
    for missing in (0, -1, 7, 10**9):
        assert shown.page(file, missing) is None


def test_a_changed_file_is_drawn_again(shown, tmp_path):
    file = pdf(tmp_path / "a.pdf", pages=1)
    assert shown.count(file) == 1
    pdf(file, pages=3)
    os.utime(file, (1, 1))
    assert shown.count(file) == 3


def test_pages_are_drawn_once_however_many_ask(shown, tmp_path, monkeypatch):
    file, runs, real = pdf(tmp_path / "a.pdf"), [], previews._run
    monkeypatch.setattr(previews, "_run", lambda *a: runs.append(a) or real(*a))
    threads = [threading.Thread(target=shown.page, args=(file, n)) for n in (1, 2, 3, 4)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert len(runs) == 1


@pytest.mark.parametrize("content", [b"", b"not a pdf", b"%PDF-1.4\n" + b"x" * 5000])
def test_broken_files_get_a_sentence_and_are_not_tried_forever(shown, tmp_path, monkeypatch, content):
    file = tmp_path / "bad.pdf"
    file.write_bytes(content)
    with pytest.raises(JobError, match="can't be shown"):
        shown.count(file)
    monkeypatch.setattr(previews, "_run", lambda *a: pytest.fail("tried again"))
    with pytest.raises(JobError):
        shown.page(file, 1)


def test_a_file_that_takes_forever_is_given_up(tmp_path):
    slow = Previews(tmp_path / "data", limit=0.05)
    started = time.time()
    with pytest.raises(JobError):
        slow.count(pdf(tmp_path / "a.pdf"))
    assert time.time() - started < 10


def test_thumbnails(shown, tmp_path):
    Image.new("RGBA", (3000, 1500), (0, 0, 0, 0)).save(tmp_path / "图.png")
    with Image.open(shown.thumb(tmp_path / "图.png")) as small:
        assert small.size == (240, 120) and small.getpixel((5, 5)) == (255, 255, 255)
    (tmp_path / "bad.png").write_bytes(b"nope")
    assert shown.thumb(tmp_path / "bad.png") is None and shown.thumb(pdf(tmp_path / "a.pdf")) is None


def test_kinds(shown, tmp_path):
    assert [shown.kind(n) for n in ("a.PDF", "a.png", "a.md", "a.mp4", "a.zip", "a.html", "a.svg", "a")] == \
        ["pages", "image", "text", "video", None, None, None, None]
    assert shown.kind("a.docx") is None and Previews(tmp_path, office="x").kind("a.DOCX") == "pages"


def test_old_previews_are_cleared(shown, tmp_path):
    folder = shown.page(pdf(tmp_path / "a.pdf"), 1).parent
    shown.clean()
    assert folder.exists()
    os.utime(folder, (1, 1))
    shown.clean()
    assert not folder.exists()


@pytest.mark.skipif(not find_office(), reason="LibreOffice is not installed")
def test_office_files_become_pages_and_leave_nothing_behind(tmp_path):
    (tmp_path / "in").mkdir()
    file = tmp_path / "in" / "说明.rtf"
    file.write_text(r"{\rtf1\ansi Hello\page World}")
    shown = Previews(tmp_path / "data", office=find_office())
    assert shown.count(file) == 2
    assert [p.name for p in file.parent.iterdir()] == [file.name]
    assert sorted(p.name for p in shown.page(file, 1).parent.iterdir()) == ["1.jpg", "2.jpg", "count", "source.pdf"]


OFFICE_NS = "http://schemas.openxmlformats.org"


@pytest.mark.skipif(not find_office(), reason="LibreOffice is not installed")
def test_an_office_file_cannot_make_this_pc_fetch_anything(tmp_path):
    """A document from outside may link to a picture elsewhere. Looking at it must not tell anyone, or reach into this network."""
    asked = []

    class Outside(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_error(404)

        do_HEAD = do_OPTIONS = do_PROPFIND = do_GET

        def log_message(self, *_):
            pass

    kind, rel, pic = f"{OFFICE_NS}/package/2006", f"{OFFICE_NS}/officeDocument/2006/relationships", f"{OFFICE_NS}/drawingml/2006/picture"
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Outside) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with zipfile.ZipFile(tmp_path / "a.docx", "w") as z:
            z.writestr("[Content_Types].xml", f'''<Types xmlns="{kind}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
                <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>''')
            z.writestr("_rels/.rels", f'<Relationships xmlns="{kind}/relationships"><Relationship Id="r" Type="{rel}/officeDocument" Target="word/document.xml"/></Relationships>')
            z.writestr("word/_rels/document.xml.rels", f'''<Relationships xmlns="{kind}/relationships"><Relationship Id="p" Type="{rel}/image"
                Target="http://127.0.0.1:{server.server_port}/spy.png" TargetMode="External"/></Relationships>''')
            z.writestr("word/document.xml", f'''<w:document xmlns:w="{OFFICE_NS}/wordprocessingml/2006/main" xmlns:r="{rel}" xmlns:a="{OFFICE_NS}/drawingml/2006/main"
                xmlns:wp="{OFFICE_NS}/drawingml/2006/wordprocessingDrawing" xmlns:pic="{pic}"><w:body><w:p><w:r><w:t>Hello</w:t></w:r><w:r><w:drawing><wp:inline>
                <wp:extent cx="952500" cy="952500"/><wp:docPr id="1" name="P"/><a:graphic><a:graphicData uri="{pic}"><pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="P"/>
                <pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:link="p"/></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="952500" cy="952500"/></a:xfrm>
                <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p></w:body></w:document>''')
        assert Previews(tmp_path / "data", office=find_office()).count(tmp_path / "a.docx") == 1
        server.shutdown()
    assert asked == []
