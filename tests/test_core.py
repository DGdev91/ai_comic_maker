"""Core logic checks, no models needed. Run: python tests/test_core.py (or pytest)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPen

app = QGuiApplication.instance() or QGuiApplication(sys.argv)

from ai_comicmaker import bubbles, imagegen, story
from ai_comicmaker.llm import parse_json
from ai_comicmaker.model import Character, Page, Panel, Project, tags


def test_layout_validation_and_order():
    p = Project(cols=2, rows=3)
    page = Page([Panel(0, 0, 2, 1), Panel(0, 1), Panel(1, 1), Panel(0, 2, 2, 1)])
    assert p.validate_page(page) == []
    assert p.validate_page(Page([Panel(0, 0, 2, 1), Panel(1, 0)]))[0].startswith("panel 2 overlaps")
    assert "outside" in p.validate_page(Page([Panel(1, 0, 2, 1)]))[0]
    assert p.validate_page(Page([Panel(0, 0)])) == ["some grid cells are empty"]
    assert [x.col for x in p.reading_order(page)][1:3] == [0, 1]
    p.rtl = True
    assert [x.col for x in p.reading_order(page)][1:3] == [1, 0]


def test_panel_size():
    p = Project(cols=2, rows=3, page_ratio=1.414)
    w, h = p.panel_size(Panel(0, 0, 2, 1))  # wide panel
    assert w > h and w % 64 == 0 and h % 64 == 0
    w, h = p.panel_size(Panel(0, 0, 1, 3))  # tall panel
    assert h > w


def test_apply_layout_fixes_llm_output():
    p = Project(cols=2, rows=1)
    p.characters = [Character("Old_Tom", variants=["images/x.png"], chosen=0)]
    errors = story.apply_layout(p, {"title": "T", "style": "ink", "rtl": True,
                                    "characters": [{"name": "Old Tom", "description": "old man"}],
                                    "pages": [{"panels": [
                                        {"col": 0, "row": 0, "w": 1, "h": 1, "prompt": "@Old Tom waves at @Kid",
                                         "balloons": [{"speaker": "Old_Tom", "kind": "shout", "text": "Hi", "position": "top left"},
                                                      {"speaker": "Kid", "kind": "speech", "text": "Hey", "position": "top left"}]}]}]})
    assert errors == ["page 1: some grid cells are empty"]
    tom = p.character("Old_Tom")
    assert tom and tom.chosen == 0, "existing character images are kept"
    assert p.character("Kid"), "tags missing from the character list are added"
    pn = p.pages[0].panels[0]
    assert tags(pn.prompt) == ["Old_Tom", "Kid"]
    assert pn.balloons[0].kind == "speech" and pn.balloons[1].position == "top right", "no two balloons in one spot"
    prompt, refs = story.panel_image_prompt(p, Path("/proj"), pn, max_refs=4, ref_label="<Picture {n}>")
    assert refs == [Path("/proj/images/x.png")] and "@" not in prompt and "<Picture 1>" in prompt
    assert "Two EMPTY" in prompt and "top right with its tail pointing to Kid" in prompt


def test_save_load_roundtrip():
    p = Project(title="X")
    story.apply_layout(p, {"characters": [], "pages": [{"panels": [
        {"col": 0, "row": 0, "w": 2, "h": 3, "prompt": "a", "balloons": [{"speaker": "", "kind": "caption", "text": "c"}]}]}]})
    with tempfile.TemporaryDirectory() as d:
        p.save(Path(d))
        assert Project.load(Path(d)) == p


def test_parse_json_and_args():
    assert parse_json('Sure!\n```json\n{"a": {"b": 1}}\n```') == {"a": {"b": 1}}
    assert parse_json('blah {"a": 2} blah') == {"a": 2}
    preset = imagegen.SDPreset("x", ["--steps", "4"], max_refs=1)
    cmd = imagegen.build_args("sd", preset, "p", Path("o.png"), 64, 128, 7, refs=[Path("a"), Path("b")])
    assert cmd == ["sd", "--steps", "4", "-p", "p", "-W", "64", "-H", "128", "-s", "7", "-o", "o.png", "-r", "a"]


def test_bubble_detection_and_matching():
    img = QImage(800, 600, QImage.Format_RGB32)
    qp = QPainter(img)
    grad = QLinearGradient(0, 0, 800, 600)
    grad.setColorAt(0, QColor(200, 120, 60))
    grad.setColorAt(1, QColor(40, 60, 120))
    qp.fillRect(img.rect(), grad)
    qp.fillRect(QRectF(500, 420, 200, 120), Qt.white)  # white but no outline: not a balloon
    qp.setPen(QPen(Qt.black, 4))
    qp.setBrush(Qt.white)
    qp.drawEllipse(QRectF(60, 40, 260, 150))           # balloon at the top left...
    qp.setPen(QPen(Qt.black, 3))
    qp.drawText(QRectF(120, 90, 140, 40), Qt.AlignCenter, "gibberish")  # ...with garbage letters inside
    qp.end()
    found = bubbles.detect(img)
    assert len(found) == 1, found
    x, y, w, h = found[0].box
    assert abs(x - 60 / 800) < 0.03 and abs(y - 40 / 600) < 0.03 and abs(w - 260 / 800) < 0.04
    tx, ty, tw, th = found[0].text
    assert x < tx and tx + tw < x + w and tw > w * 0.5, "text area well inside the balloon"
    other = bubbles.Bubble((0.7, 0.05, 0.2, 0.2), (0, 0, 0, 0), None, 1)
    m = bubbles.match([(0.8, 0.15), (0.2, 0.15)], [found[0], other])
    assert m[0] is other and m[1] is found[0]


def test_translations_complete():
    from ai_comicmaker.i18n import missing
    assert not any(missing().values()), missing()


def test_layout_in_steps_and_compact():
    from ai_comicmaker import story
    from ai_comicmaker.llm import LLMConfig
    calls = []
    full = {"panels": [{"col": 0, "row": 0, "w": 2, "h": 3, "prompt": "@Mara waves", "balloons": []}]}

    def fake_json(cfg, messages, schema, think=0):
        calls.append(messages[-1]["content"])
        if schema is story.OUTLINE_SCHEMA:
            return {"title": "T", "style": "ink", "rtl": False, "characters": [{"name": "Mara", "description": "girl"}],
                    "pages": [{"summary": f"p{i}"} for i in range(10)]}
        n = int(messages[-1]["content"].split("exactly ")[1].split()[0])
        return {"pages": [full] * n}
    story.chat_json, story.chat = fake_json, lambda cfg, messages, **kw: "SUMMARY"
    p = Project(idea="x" * 30000, chat=[{"role": r, "content": "y" * 3000} for r in ["user", "assistant"] * 3])
    assert story.generate_layout(LLMConfig(ctx=16384), p) == []
    assert len(p.pages) == 10 and p.characters[0].name == "Mara"
    assert p.title == "Untitled", "the title is the user's: the model's plan never changes it"
    assert len(calls) == 1 + 3  # plan, then pages 1-4, 5-8, 9-10
    assert p.chat[0]["content"].endswith("SUMMARY") and p.chat[1]["role"] == "user" and len(p.chat) == 3


def test_balloon_languages():
    from ai_comicmaker.model import Balloon
    p = Project(language="it", pages=[Page([Panel(0, 0, balloons=[Balloon("Ciao", "Mara"), Balloon("Bum!", kind="sfx")])])])
    a, b = p.balloons()
    p.switch_language("en")
    assert a.text == "" and a.texts == {"it": "Ciao"}, "a new language starts empty"
    a.text = "Hi"
    p.switch_language("it")
    assert (a.text, a.texts, p.language) == ("Ciao", {"en": "Hi"}, "it")
    with tempfile.TemporaryDirectory() as d:
        p.save(Path(d))
        assert Project.load(Path(d)) == p

    def fake_json(cfg, messages, schema, think=0):  # the model skips id 1: that balloon stays untranslated
        assert '"Ciao"' in messages[-1]["content"] and "Italian into French" in messages[0]["content"]
        return {"balloons": [{"id": 0, "text": " Salut "}]}
    story.chat_json = fake_json
    from ai_comicmaker.llm import LLMConfig
    assert story.translate(LLMConfig(), p, "fr") == [(a, "Salut")]
    assert p.language == "it" and a.text == "Ciao", "translate changes nothing by itself"


def test_export_png():
    from ai_comicmaker import export
    p = Project(title='A/B: "x"', language="it", pages=[Page([Panel(0, 0, 2, 3)]), Page([Panel(0, 0, 2, 3)])])
    with tempfile.TemporaryDirectory() as d:
        export.export_png(p, Path(d), Path(d))
        assert sorted(f.name for f in Path(d).iterdir()) == ["A_B_ _x_ (it) 001.png", "A_B_ _x_ (it) 002.png"]
        assert QImage(str(Path(d) / "A_B_ _x_ (it) 001.png")).width() == export.PAGE_W
        import zipfile
        for kw, name, mime in (({}, "p1.jpg", "image/jpeg"), ({"image": "png", "width": 800}, "p1.png", "image/png")):
            export.export_epub(p, Path(d), Path(d) / "t.epub", **kw)
            with zipfile.ZipFile(Path(d) / "t.epub") as z:  # closed: Windows cannot delete an open file
                assert mime in z.read("OEBPS/content.opf").decode()
                assert QImage.fromData(z.read(f"OEBPS/img/{name}")).width() == kw.get("width", export.PAGE_W)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
