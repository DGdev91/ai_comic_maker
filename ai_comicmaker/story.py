"""Phase 1 (story interview + layout) and prompt building for phases 2-3."""
import json
import re
from pathlib import Path

from .i18n import tr
from .llm import LLMConfig, chat, chat_json, tokens
from .model import POSITIONS, Balloon, Character, Page, Panel, Project, tags

INTERVIEW = """You are an experienced comic and manga writer helping the user develop a comic.
The user gives a rough story idea and the target length. In your first reply:
1. Say whether western (left-to-right) or manga (right-to-left) reading suits this story best, and why, in one or two sentences.
2. Ask the few questions (at most 5) that most help to clarify and enrich the plot, characters, setting, tone and art style.
In later replies, keep refining the story with the user and ask follow-up questions only when useful.
Be concise. Always answer in the language the user writes in."""

OUTLINE = """Now plan the comic we discussed, as JSON. This plan is all the writer of the pages will see,
so put everything that matters in it.
- "style": one line in English describing only how every image looks: medium, color or black and white,
  line work, shading. Follow what the user asked; if nothing was said, choose what suits the story.{style}
- "characters": every recurring character, with a tag "name" (letters, digits and underscore only, e.g. Mara or Dr_Kell)
  and a "description" in English of their look (age, build, face, hair, clothes, distinctive details) and personality.
- "pages": about {pages} pages; for each one a "summary" of a few sentences: what happens, the key lines of dialogue
  and the mood, so that the story flows from page to page."""

PAGES = """You draw up comic pages from a story plan, as JSON.

Rules:
- Each page is a grid of {cols} columns x {rows} rows of cells (col 0..{maxc}, row 0..{maxr}, row 0 at the top).
- A panel covers a rectangle of cells: col, row, w (columns spanned), h (rows spanned). The panels of a page must cover
  every cell exactly once, without overlaps. Use bigger panels (2 cells, a whole row, even the whole page) for the
  important or dramatic moments, and small panels for fast action and dialogue. Vary the layouts between pages.
- col 0 is always the LEFT column of the page. Reading order is {order}, so arrange the story accordingly.
- "prompt": an image-generation prompt in ENGLISH describing only what is drawn: scene, framing (close-up, wide shot...),
  pose, expression, lighting. Write each character as @Name (the exact tag from the characters list) instead of
  describing their appearance. Never ask for text, letters or speech bubbles in the prompt: balloons are added separately.
- "balloons": dialogue, thoughts, captions and sound effects for the panel, in {language}. Keep each one short,
  at most 3 speech/thought balloons per panel. "speaker" is the exact character tag. "position" is where the balloon
  goes in the panel: near the speaker but not over faces, usually at the top; never two balloons in the same position.
  Put the balloons in reading order ({order}).

Story plan:
{plan}"""

COMPACT = """Summarize our whole discussion so far for a writer who will continue it without seeing it: the story,
every decision taken (plot, characters with names and looks, setting, tone, art style, reading direction, length)
and the questions still open. Be complete but concise, in the language the user writes in."""

BATCH = 4  # pages written per request: keeps each reply short whatever the comic length

KINDS = ["speech", "thought", "caption", "sfx"]

BALLOON = {"type": "object",
           "properties": {"speaker": {"type": "string"}, "kind": {"type": "string", "enum": KINDS},
                          "text": {"type": "string"}, "position": {"type": "string", "enum": list(POSITIONS)}},
           "required": ["speaker", "kind", "text", "position"]}
PANEL = {"type": "object",
         "properties": {"col": {"type": "integer"}, "row": {"type": "integer"},
                        "w": {"type": "integer"}, "h": {"type": "integer"},
                        "prompt": {"type": "string"}, "balloons": {"type": "array", "items": BALLOON}},
         "required": ["col", "row", "w", "h", "prompt", "balloons"]}
PAGES_SCHEMA = {"type": "object", "required": ["pages"], "properties": {"pages": {"type": "array", "items": {
    "type": "object", "properties": {"panels": {"type": "array", "items": PANEL}}, "required": ["panels"]}}}}
OUTLINE_SCHEMA = {
    "type": "object",
    "properties": {
        "style": {"type": "string"},
        "characters": {"type": "array", "items": {
            "type": "object", "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
            "required": ["name", "description"]}},
        "pages": {"type": "array", "items": {"type": "object", "properties": {"summary": {"type": "string"}},
                                             "required": ["summary"]}},
    },
    "required": ["style", "characters", "pages"],
}

LANGS = {"en": "English", "it": "Italian", "es": "Spanish", "fr": "French", "de": "German", "ja": "Japanese",
         "pt": "Portuguese", "zh": "Chinese", "ko": "Korean", "ru": "Russian"}


def interview_messages(project: Project) -> list[dict]:
    first = f"Title: {project.title}\nStory idea: {project.idea}\nTarget length: about {project.target_pages} pages."
    return [{"role": "system", "content": INTERVIEW}, {"role": "user", "content": first}, *project.chat]


def compact(cfg: LLMConfig, project: Project, force: bool = False) -> bool:
    """Like /compact: when the interview takes more than half the context, older messages become one summary.
    The last exchange is kept as it is."""
    if not force and tokens(interview_messages(project)) < cfg.ctx // 2:
        return False
    cut = len(project.chat) - 2
    while cut > 0 and project.chat[cut]["role"] != "user":  # what stays must start with a user message
        cut -= 1
    if cut <= 0:
        return False
    old = Project(idea=project.idea, target_pages=project.target_pages, chat=project.chat[:cut])
    summary = chat(cfg, [*interview_messages(old), {"role": "user", "content": COMPACT}], temperature=0.3)
    project.chat[:cut] = [{"role": "assistant", "content": "[Summary of the discussion so far]\n" + summary}]
    return True


def generate_layout(cfg: LLMConfig, project: Project, progress=lambda text: None) -> list[str]:
    """Phase 1 in steps, so no reply has to hold the whole comic: compact the interview if needed, plan the
    story (the model may think here), then write the pages a few at a time from the plan alone.
    Returns layout problems, if any."""
    progress(tr("Summarizing the discussion..."))
    compact(cfg, project)
    progress(tr("Planning the story..."))
    chosen = f'\n  The user chose this art style, use it as it is: "{project.style}".' if project.style else ""
    ask = OUTLINE.format(pages=project.target_pages, style=chosen)
    plan = chat_json(cfg, [*interview_messages(project), {"role": "user", "content": ask}], OUTLINE_SCHEMA, think=None)
    # the user's choices in the Story tab win over the model's
    plan["rtl"], plan["style"] = project.rtl, project.style or plan.get("style", "")
    plan["title"] = project.title  # the title is the user's, never the model's
    order = "right-to-left (manga)" if project.rtl else "left-to-right"
    system = PAGES.format(cols=project.cols, rows=project.rows, maxc=project.cols - 1, maxr=project.rows - 1, order=order,
                          language=LANGS.get(project.language, project.language),
                          plan=json.dumps(plan, ensure_ascii=False, indent=1))
    summaries, pages, short = plan.get("pages") or [], [], []
    for first in range(0, len(summaries), BATCH):
        last = min(first + BATCH, len(summaries))
        progress(tr("Writing pages {first}-{last} of {total}...").format(first=first + 1, last=last, total=len(summaries)))
        ask = f"Write pages {first + 1} to {last} of the plan: exactly {last - first} pages, in order."
        messages = [{"role": "system", "content": system}, {"role": "user", "content": ask}]
        batch = chat_json(cfg, messages, PAGES_SCHEMA).get("pages", [])[:last - first]
        errors = [f"page {first + i}: {e}" for i, pg in enumerate(batch, 1) for e in project.validate_page(make_page(pg))]
        if errors:  # one repair round: small models often leave holes in the grid
            fix = "Fix these layout problems and return these pages again:\n" + "\n".join(errors)
            messages += [{"role": "assistant", "content": json.dumps({"pages": batch})}, {"role": "user", "content": fix}]
            batch = chat_json(cfg, messages, PAGES_SCHEMA).get("pages", [])[:last - first] or batch
        if len(batch) < last - first:
            short.append(f"pages {first + len(batch) + 1}-{last}: the model did not write them, add them by hand")
        pages += batch
    return apply_layout(project, {**plan, "pages": pages}) + short


def make_page(data: dict) -> Page:
    return Page([Panel(int(p["col"]), int(p["row"]), int(p.get("w", 1)), int(p.get("h", 1)), p.get("prompt", ""),
                       [Balloon(b["text"], b.get("speaker", ""), b.get("kind") if b.get("kind") in KINDS else "speech",
                                b.get("position", "")) for b in p.get("balloons", [])])
                 for p in data.get("panels", [])])


def apply_layout(project: Project, data: dict) -> list[str]:
    project.style = data.get("style") or project.style
    project.rtl = bool(data.get("rtl", project.rtl))
    old = {c.name: c for c in project.characters}  # keep images already made for a character
    project.characters = []
    for c in data.get("characters", []):
        name = "".join(ch if ch.isalnum() else "_" for ch in c["name"].strip()).strip("_") or "Character"
        ch = old.get(name) or Character(name)
        ch.description = c.get("description", ch.description)
        project.characters.append(ch)
    project.pages = [make_page(pg) for pg in data.get("pages", [])]
    for page in project.pages:
        for panel in page.panels:
            for c in project.characters:  # "@Old Tom" written for the tag Old_Tom
                if "_" in c.name:
                    panel.prompt = panel.prompt.replace("@" + c.name.replace("_", " "), "@" + c.name)
            spread_positions(panel)
            # tags used in prompts but missing from the list
            for t in tags(panel.prompt):
                if not project.character(t):
                    project.characters.append(Character(t))
    return [f"page {i}: {e}" for i, pg in enumerate(project.pages, 1) for e in project.validate_page(pg)]


SPARE = ["top left", "top right", "middle left", "middle right", "bottom left", "bottom right", "top center", "bottom center"]


def spread_positions(panel: Panel):
    """Missing, invalid or repeated positions get a free spot: balloons must not overlap."""
    used = set()
    for b in panel.balloons:
        if b.position not in POSITIONS or b.position in used:
            b.position = next((p for p in SPARE if p not in used), "top left")
        used.add(b.position)


def refine_character(cfg: LLMConfig, project: Project, ch: Character) -> str:
    msg = (f"Art style: {project.style or 'comic book'}\nCharacter: {ch.name}\nDescription: {ch.description}\n\n"
           "Write ONE image-generation prompt in English for a character reference image of this character: "
           "full body, front view, neutral pose, plain light background, every visual detail needed to draw them "
           "consistently (age, build, face, hair, clothes, colors). Follow the art style exactly, including whether it is "
           "in color or black and white. No text in the image. Reply with the prompt only, no title or comments.")
    text = chat(cfg, [{"role": "user", "content": msg}], temperature=0.4)
    return re.sub(r"^\s*\**\s*(image )?prompt\s*:?\s*\**:?\s*", "", text, flags=re.I).strip().strip('"')


def character_image_prompt(project: Project, folder: Path, ch: Character,
                           ref_label: str = "reference image {n}") -> tuple[str, list[Path]]:
    prompt = ch.prompt or f"character reference sheet of {ch.name}, {ch.description}, full body, plain background, no text"
    if ch.refs:
        labels = ", ".join(ref_label.format(n=n) for n in range(1, len(ch.refs) + 1))
        prompt = f"The same character as in {labels}. {prompt}"
    if project.style:
        prompt += f". Style: {project.style}"
    return prompt, [folder / r for r in ch.refs]


def panel_image_prompt(project: Project, folder: Path, panel: Panel, max_refs: int,
                       ref_label: str = "reference image {n}") -> tuple[str, list[Path]]:
    """Expand @tags into character descriptions; chosen character images become reference images.
    Speech and thought balloons are requested EMPTY at their positions: the app letters them later."""
    refs, notes = [], []
    # tagged names, plus names the LLM wrote without the @
    names = dict.fromkeys(tags(panel.prompt) + [c.name for c in project.characters
                                                if re.search(rf"\b{re.escape(c.name).replace('_', '[_ ]')}\b", panel.prompt)])
    for name in names:
        ch = project.character(name)
        if not ch:
            continue
        ref = folder / ch.variants[ch.chosen] if ch.chosen is not None else (folder / ch.refs[0] if ch.refs else None)
        if ref and len(refs) < max_refs:
            refs.append(ref)
            notes.append(f"{name} looks exactly like the character in {ref_label.format(n=len(refs))}")
        elif ch.prompt or ch.description:
            notes.append(f"{name}: {ch.prompt or ch.description}")
    text = panel.prompt.replace("@", "")
    parts = [f"Comic panel. {text}", *notes, f"Style: {project.style}" if project.style else "", balloon_request(project, panel)]
    return ". ".join(p.rstrip(".") for p in parts if p), refs


def balloon_request(project: Project, panel: Panel) -> str:
    drawn = [b for b in panel.balloons if b.kind in ("speech", "thought")]
    if not drawn:
        return "No text, no letters, no speech balloons"
    items = []
    for b in drawn:
        size = "large " if len(b.text) > 70 else "small " if len(b.text) < 18 else ""
        who = b.speaker.replace("_", " ") if project.character(b.speaker) else ""
        if b.kind == "thought":
            shape = f"a {size}cloud-shaped thought balloon at the {b.position}"
            tail = f" with a trail of small circles towards {who}" if who else ""
        else:
            shape = f"a {size}oval speech balloon at the {b.position}"
            tail = f" with its tail pointing to {who}" if who else " with its tail pointing out of the panel"
        items.append(shape + tail)
    n = len(items)
    return (f"{('One', 'Two', 'Three', 'Four', 'Five', 'Six')[min(n, 6) - 1]} EMPTY white balloon{'s' if n > 1 else ''} "
            f"with thin black outlines and NO text inside: " + "; ".join(items) + ". No other text or letters anywhere")


TRANSLATE = """Translate the balloons of a comic from {src} into {dst}. Title: {title}. Characters: {names}.
Write natural, idiomatic {dst} that a comic letterer would use: keep it short, keep each character's voice and tone,
adapt sound effects and exclamations to {dst} comics. Keep names as they are. Return every id with its translation."""

TRANSLATE_SCHEMA = {"type": "object", "required": ["balloons"], "properties": {"balloons": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "integer"}, "text": {"type": "string"}}, "required": ["id", "text"]}}}}


def translate(cfg: LLMConfig, project: Project, dst: str, progress=lambda text: None) -> list[tuple[Balloon, str]]:
    """AI translation of the current balloon texts into dst, one page per request (the page is the context).
    Returns (balloon, translation) pairs; the caller stores them, so nothing changes if this fails halfway."""
    system = TRANSLATE.format(src=LANGS.get(project.language, project.language), dst=LANGS.get(dst, dst),
                              title=project.title, names=", ".join(c.name for c in project.characters) or "-")
    out = []
    for n, page in enumerate(project.pages, 1):
        todo = [b for pn in project.reading_order(page) for b in pn.balloons if b.text.strip()]
        if not todo:
            continue
        progress(tr("Translating page {n} of {total}...").format(n=n, total=len(project.pages)))
        items = [{"id": i, "kind": b.kind, "speaker": b.speaker, "text": b.text} for i, b in enumerate(todo)]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(items, ensure_ascii=False)}]
        got = {r.get("id"): r.get("text", "") for r in chat_json(cfg, messages, TRANSLATE_SCHEMA).get("balloons", [])}
        out += [(b, got[i].strip()) for i, b in enumerate(todo) if isinstance(got.get(i), str)]  # missing ones stay empty
    return out
