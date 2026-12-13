<p align="center"><img src="docs/banner.svg" alt="AI Comic Maker" width="100%"></p>

# AI Comic Maker

Creates comics with AI. A language model ([llama.cpp](https://github.com/ggml-org/llama.cpp) or any custom OpenAI-Compatible API) writes the script and page layout with you,
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) draws the characters and panels,
and the app assembles a PDF and a fixed-layout EPUB. Runs on Linux and Windows (Vulkan), macOS (Metal).

**New here? Read the [user guide](docs/GUIDE.md)**: a quick tour of the app, with screenshots.

## Download

Ready-to-run builds, no Python needed, are on the [**Releases**](https://github.com/DGdev91/ai_comic_maker/releases) page:

- **Linux**: `ai_comicmaker-*-linux-x86_64.AppImage`. Make it executable (`chmod +x`, or Properties → Permissions), then double-click it.
- **Windows**: `ai_comicmaker-*-windows-x86_64.zip`. Extract it and run `ai_comicmaker\ai_comicmaker.exe`.
  The build is not signed: if SmartScreen warns, choose *More info → Run anyway*.
- **macOS** (Apple Silicon): `ai_comicmaker-*-macos-aarch64.dmg`. Drag the app into Applications.
  The build is not signed: the first time, right-click the app and choose *Open*.

## Run from source

```sh
python -m ai_comicmaker    # from this folder (the one with pyproject.toml), PySide6 and numpy installed
# or install it once, then run `ai_comicmaker` from anywhere:
pip install --user -e .    # or: uv run ai_comicmaker
```

At first start the app asks for a **storage folder** for engines and models (default below). Models already
anywhere inside it are found and reused, so it can be an existing model collection. In **Setup**, download the
engines (`llama-server`, `sd-cli`) and the models, or use files already on disk (*Use existing...*).
Then **File → New project** and follow the tabs (step by step, with screenshots, in the [user guide](docs/GUIDE.md)):

1. **Story**: describe the idea, chat with the AI, then *Generate layout*.
   **Layout**: edit pages, panels (grid cells), prompts and balloons by hand.
   Balloons can have text in several languages: *Balloon language* (Story, Layout, Export) switches between them,
   *Translate with AI...* translates the current one into another; every text stays editable by hand.
2. **Characters**: optional reference images, AI-written prompt, generate and pick (★) a reference image.
3. **Panels**: generate the panels. The chosen character images are passed as reference images for consistency.
   Speech and thought balloons are drawn **empty** by the image model, at the position chosen for each balloon,
   with the tail towards the speaker; the app then finds them (`bubbles.py`), erases stray letters and writes the
   text. Balloons it cannot find are drawn by the app. Captions and sound effects are always drawn by the app.
4. **Export**: preview, PDF, EPUB.

## Language models

- **Local**: the app starts `llama-server` with the chosen GGUF and stops it before generating images, so the GPU is free.
- **Remote**: any OpenAI-compatible API (OpenAI, OpenRouter, Gemini, Anthropic compatibility endpoint, Ollama, LM Studio...).

## Files

- A project is a folder: `project.json` + `images/` (every generated variant is kept) + `refs/`.
- Storage folder (engines, models), default: `~/.local/share/ai_comicmaker`, `%LOCALAPPDATA%\ai_comicmaker`,
  `~/Library/Application Support/ai_comicmaker`.
- `settings.json`: `~/.config/ai_comicmaker`, `%APPDATA%\ai_comicmaker`, `~/Library/Application Support/ai_comicmaker`.
  API keys are stored there in plain text (user-only permissions).

## Model catalog

- Image: MiniMax H3 Image (default: W4A8 + P-H3 text encoder, about 19 GB; up to 16 reference images), FLUX.3 Image Klein.
Sould theorically work with any model supported by stable-diffusion.cpp, but i suggest to use something that support reference pictures.
- Language: Qwen4 35B-A3B, Gemma 4 (26B-A4B, 12B, E4B), Qwen3 4B. Any other GGUF supported by llama.cpp should work fine too.
It's also possible to use a custom OpenAI-compatible API.

## Translations

English is the source language: UI strings are English in the code (`tr("...")`), and any string missing from a
translation falls back to English. Translations live in `ai_comicmaker/i18n/<code>.json`: Italian, Spanish, French,
German, Portuguese, Russian, Japanese, Chinese, Korean. To add one, copy `it.json`, translate the values, add the
language name to `NAMES` in `i18n.py`, and check with `python -m ai_comicmaker.i18n`.
On Linux, Japanese, Chinese and Korean need a CJK font (e.g. `noto-fonts-cjk`).

## Development

### Tests

```sh
python tests/test_core.py    # or: pytest
```

They need no models or GPU: they check layout validation, balloon detection, prompt building, save/load,
language switching and that every translation is complete.

### Ready-to-run builds

To build the package for the system you are on (AppImage on Linux, zip on Windows, dmg on macOS):

```sh
pip install . pyinstaller pillow
python packaging/build.py    # result in dist/
```

PyInstaller can only build for the system it runs on, so the packages for all three systems are built on GitHub
by `.github/workflows/release.yml`.

### Publishing a version

1. Raise `version` in `pyproject.toml` (it goes into the file names).
2. Commit, then tag and push: `git tag v0.2.0 && git push && git push --tags`.
3. GitHub runs the tests, builds the three packages and attaches them to the `v0.2.0` release.

### Updating the engines

The app does not ship `llama-server` and `sd-cli`: it downloads them from the GitHub releases of
[llama.cpp](https://github.com/ggml-org/llama.cpp/releases) and
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp/releases). The release it downloads is
fixed by the `tag` of each entry in `ENGINES` (`ai_comicmaker/resources.py`), so a new upstream release can
never break the app by surprise. To update an engine:

1. Put the newer release tag in `ENGINES`.
2. In the app, download the engine again from **Setup**. Each version goes into its own folder, so the old one stays.
3. Test it: generate a layout (`llama-server`) and a few panels (`sd-cli`). sd-cli options change often:
   if image generation fails, compare the options the app passes with the new `sd-cli --help`. They are in
   `ai_comicmaker/imagegen.py` (`build_args`: prompt, size, seed, reference images) and in
   `ai_comicmaker/resources.py` (`_H3_ARGS`, `_KLEIN_ARGS`: options of each image model). Image models already
   added in Setup keep the options they had: change them there, or add the model again.
