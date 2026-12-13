"""UI translations: English source strings, one JSON file per language in i18n/ ({"English": "Translated"}).

To add a language, copy i18n/it.json to i18n/<code>.json, translate the values and add its name to NAMES;
`python -m ai_comicmaker.i18n` lists strings missing from each file.
"""
import ast
import json
import re
import sys
from pathlib import Path

DIR = Path(__file__).parent / "i18n"
NAMES = {"en": "English", "it": "Italiano", "es": "Español", "fr": "Français", "de": "Deutsch", "ja": "日本語",
         "pt": "Português", "zh": "中文", "ko": "한국어", "ru": "Русский"}
_table: dict[str, str] = {}


def languages() -> list[str]:
    return ["en", *sorted(p.stem for p in DIR.glob("*.json"))]


def set_language(code: str):
    global _table
    f = DIR / f"{code}.json"
    _table = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def tr(text: str) -> str:
    # ponytail: no plural forms; write strings like "Images: {n}" until a language really needs them
    return _table.get(text) or text


def missing() -> dict[str, list[str]]:
    used = set()
    for src in Path(__file__).parent.glob("*.py"):
        literals = re.findall(r"""\btr\(("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\)""", src.read_text(encoding="utf-8"))
        used |= {ast.literal_eval(lit) for lit in literals}
    from .resources import IMAGE_CATALOG  # catalog notes are shown through tr()
    used |= {m.notes for m in IMAGE_CATALOG if m.notes}
    return {code: sorted(used - json.loads((DIR / f"{code}.json").read_text(encoding="utf-8")).keys())
            for code in languages()[1:]}


if __name__ == "__main__":
    for code, strings in missing().items():
        print(f"{code}: {len(strings)} missing", *strings, sep="\n  ")
    sys.exit(any(missing().values()))
