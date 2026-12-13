"""Project data: one folder = project.json + images/. Every generated variant is kept on disk."""
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

TAG = re.compile(r"@(\w+)")  # characters are marked in prompts as @Name
POSITIONS = {f"{v} {h}": ((0.2, 0.5, 0.8)[i], (0.15, 0.5, 0.85)[j])  # balloon position -> point in the panel
             for j, v in enumerate(("top", "middle", "bottom")) for i, h in enumerate(("left", "center", "right"))}


def tags(text: str) -> list[str]:
    """Character names referenced in a prompt, in order, without duplicates."""
    return list(dict.fromkeys(TAG.findall(text)))


@dataclass
class Balloon:
    text: str
    speaker: str = ""        # character name, empty for captions
    kind: str = "speech"     # speech | thought: drawn empty by the image model, lettered by the app
                             # caption | sfx: drawn entirely by the app
    position: str = "top left"  # a key of POSITIONS
    texts: dict[str, str] = field(default_factory=dict)  # the text in the other languages (text = Project.language)

    @property
    def point(self):
        return POSITIONS.get(self.position, POSITIONS["top left"])


@dataclass
class Panel:
    col: int
    row: int
    w: int = 1               # span in grid cells
    h: int = 1
    prompt: str = ""
    balloons: list[Balloon] = field(default_factory=list)
    variants: list[str] = field(default_factory=list)  # image paths relative to project dir
    chosen: int | None = None

    def cells(self):
        return {(c, r) for c in range(self.col, self.col + self.w) for r in range(self.row, self.row + self.h)}


@dataclass
class Page:
    panels: list[Panel] = field(default_factory=list)


@dataclass
class Character:
    name: str                # the @tag, no spaces
    description: str = ""    # user's words
    prompt: str = ""         # LLM-refined image prompt
    refs: list[str] = field(default_factory=list)      # user-supplied images
    variants: list[str] = field(default_factory=list)
    chosen: int | None = None


@dataclass
class Project:
    title: str = "Untitled"
    idea: str = ""
    target_pages: int = 4
    rtl: bool = False        # manga reading order
    cols: int = 2
    rows: int = 3
    page_ratio: float = 1.414  # height / width (A4/B5-ish)
    style: str = ""          # global art style appended to every image prompt
    language: str = "en"     # language of the balloons
    characters: list[Character] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)
    chat: list[dict] = field(default_factory=list)  # phase-1 conversation, to resume it

    def save(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / "project.json.tmp"
        tmp.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(folder / "project.json")  # atomic: a crash never leaves a half-written project

    @classmethod
    def load(cls, folder: Path) -> "Project":
        d = json.loads((folder / "project.json").read_text(encoding="utf-8"))
        d["characters"] = [Character(**c) for c in d.get("characters", [])]
        d["pages"] = [
            Page([Panel(**{**p, "balloons": [Balloon(**{k: v for k, v in b.items() if k in Balloon.__dataclass_fields__})
                                             for b in p.get("balloons", [])]}) for p in pg["panels"]])
            for pg in d.get("pages", [])
        ]
        return cls(**d)

    def balloons(self) -> list[Balloon]:
        return [b for pg in self.pages for pn in pg.panels for b in pn.balloons]

    def switch_language(self, code: str):
        """Balloon text in another language: the current text is kept in texts, the new one (maybe empty) comes out."""
        if code == self.language:
            return
        for b in self.balloons():
            b.texts[self.language] = b.text
            b.text = b.texts.pop(code, "")
        self.language = code

    def character(self, name: str) -> Character | None:
        return next((c for c in self.characters if c.name == name), None)

    def validate_page(self, page: Page) -> list[str]:
        """Problems with a page layout: out of bounds, overlaps, empty cells."""
        errors, used = [], set()
        for i, p in enumerate(page.panels, 1):
            if p.w < 1 or p.h < 1 or p.col < 0 or p.row < 0 or p.col + p.w > self.cols or p.row + p.h > self.rows:
                errors.append(f"panel {i} is outside the {self.cols}x{self.rows} grid")
                continue
            if used & p.cells():
                errors.append(f"panel {i} overlaps another panel")
            used |= p.cells()
        if not errors and len(used) < self.cols * self.rows:
            errors.append("some grid cells are empty")
        return errors

    def reading_order(self, page: Page) -> list[Panel]:
        # ponytail: top-left corner sort; fine for grid layouts, breaks only on exotic nested tiers
        return sorted(page.panels, key=lambda p: (p.row, -p.col if self.rtl else p.col))

    def panel_size(self, p: Panel, megapixels: float = 1.0, multiple: int = 64) -> tuple[int, int]:
        """Pixel size for generating a panel image with the panel's aspect ratio."""
        aspect = (p.w / self.cols) / ((p.h / self.rows) * self.page_ratio)  # width / height
        h = (megapixels * 1e6 / aspect) ** 0.5
        snap = lambda v: max(multiple, round(v / multiple) * multiple)
        return snap(h * aspect), snap(h)
