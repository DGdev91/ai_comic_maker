"""Engines (llama.cpp, stable-diffusion.cpp) and model downloads.

Binaries come from the official GitHub releases, Vulkan build on Linux/Windows, Metal on macOS.
Versions are pinned: sd-cli flags change often, bump the tags after testing.
"""
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

ENGINES = {
    "llama": {
        "repo": "ggml-org/llama.cpp", "tag": "b13077", "exe": "llama-server",
        "assets": {"linux": r"bin-ubuntu-vulkan-x64\.tar\.gz$", "windows": r"bin-win-vulkan-x64\.zip$",
                   "darwin": r"bin-macos-arm64\.tar\.gz$"},
    },
    "sd": {
        "repo": "leejet/stable-diffusion.cpp", "tag": "master-1204-682da3a", "exe": "sd-cli",
        "assets": {"linux": r"bin-Linux-.*x86_64-vulkan\.zip$", "windows": r"bin-win-vulkan-x64\.zip$",
                   "darwin": r"bin-Darwin-macOS-.*-arm64\.zip$"},
    },
}


def os_name() -> str:
    return {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")


def data_dir() -> Path:
    """Default storage folder for engines and models (the user picks the real one at first start)."""
    if os_name() == "windows":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif os_name() == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "ai_comicmaker"


def config_dir() -> Path:
    """Where settings.json lives."""
    if os_name() == "windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif os_name() == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "ai_comicmaker"


@dataclass
class HFFile:
    repo: str
    file: str
    size_gb: float

    @property
    def url(self):
        return f"https://huggingface.co/{self.repo}/resolve/main/{self.file}"

    @property
    def name(self):
        return Path(self.file).name

    def find(self, root: Path) -> Path | None:
        """An existing copy anywhere under root (e.g. a ComfyUI models folder)."""
        return next((p for p in root.rglob(self.name) if p.is_file()), None) if root.exists() else None


@dataclass
class LLMCatalog:
    name: str
    files: list[HFFile]      # split GGUF: llama.cpp is given the first part and finds the others next to it
    memory_gb: float         # rough RAM+VRAM need (MoE models run fine partly in RAM)

    @property
    def size_gb(self):
        return round(sum(f.size_gb for f in self.files), 1)


@dataclass
class ImageCatalog:
    name: str
    files: dict[str, HFFile]  # sd-cli flag -> file
    args: list[str]
    max_refs: int
    vram_gb: float
    notes: str = ""
    ref_label: str = "reference image {n}"  # how prompts refer to the n-th -r image


_Q4 = "unsloth/Qwen4-35B-A3B-GGUF"
LLM_CATALOG = [
    LLMCatalog("Qwen4 35B-A3B (UD-Q4_K_XL)", [HFFile(_Q4, f"UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-0000{i}-of-00002.gguf", s)
                                              for i, s in ((1, 24.72), (2, 11.52))], 40),
    LLMCatalog("Qwen4 35B-A3B (UD-IQ3_XXS)", [HFFile(_Q4, f"UD-IQ3_XXS/Qwen4-35B-A3B-UD-IQ3_XXS-0000{i}-of-00002.gguf", s)
                                              for i, s in ((1, 17.21), (2, 11.52))], 32),
    LLMCatalog("Gemma 4 26B-A4B (UD-Q4_K_M)", [HFFile("unsloth/gemma-4-26B-A4B-it-GGUF", "gemma-4-26B-A4B-it-UD-Q4_K_M.gguf", 16.95)], 20),
    LLMCatalog("Gemma 4 12B (Q4_K_M)", [HFFile("unsloth/gemma-4-12b-it-GGUF", "gemma-4-12b-it-Q4_K_M.gguf", 7.12)], 10),
    LLMCatalog("Gemma 4 E4B (Q4_K_M)", [HFFile("unsloth/gemma-4-E4B-it-GGUF", "gemma-4-E4B-it-Q4_K_M.gguf", 4.98)], 7),
    LLMCatalog("Qwen3 4B Instruct 2507 (Q4_K_M)", [HFFile("unsloth/Qwen3-4B-Instruct-2507-GGUF", "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", 2.5)], 5),
]

_H3_SHARED = {
    "--vae": HFFile("Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors", 1.17),
    "--diffusion-model": HFFile("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", 20.98),
}
_H3_ARGS = ["--cfg-scale", "1.0", "--steps", "6", "--sampling-method", "euler", "--sigmas", "minimax-h3-image",
            "--rng", "cpu", "--offload-to-cpu", "--attn-type", "off,diffusion=flash", "--vae-tiling"]

_KLEIN_SHARED = {
    "--llm": HFFile("Qwen/Qwen3-VL-4B-Instruct-GGUF", "Qwen3VL-4B-Instruct-Q4_K_M.gguf", 2.5),
    "--vae": HFFile("Comfy-Org/Flux-2-Klein-4B", "split_files/vae/flux2-vae.safetensors", 0.34),
}
_KLEIN_ARGS = ["--cfg-scale", "1.0", "--steps", "16", "--sampling-method", "euler", "--offload-to-cpu"]

IMAGE_CATALOG = [
    ImageCatalog("MiniMax H3 Image (W4A8, P-H3 text encoder)",
                 {"--vae": _H3_SHARED["--vae"],
                  "--diffusion-model": HFFile("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_w4a8.safetensors", 12.55),
                  "--llm": HFFile("PrunaAI/P-Image-OSS-Comfy", "text_encoders/p-h3-image_text_encoder_int8_convrot.safetensors", 5.12)},
                 _H3_ARGS, max_refs=16, vram_gb=12, ref_label="<Picture {n}>",
                 notes="Up to 16 reference images. Lightest MiniMax setup (about 19 GB), fine with 32 GB of RAM."),
    ImageCatalog("MiniMax H3 Image (INT8, text encoder Q4_K_M)",
                 {**_H3_SHARED, "--llm": HFFile("leejet/MiniMax-H3-GGUF", "qwen3vl_32b_minimax_h3-Q4_K_M.gguf", 18.22)},
                 _H3_ARGS, max_refs=16, vram_gb=16, ref_label="<Picture {n}>",
                 notes="Up to 16 reference images. Weights are kept in RAM (32 GB+ recommended)."),
    ImageCatalog("MiniMax H3 Image (INT8, text encoder Q2_K)",
                 {**_H3_SHARED, "--llm": HFFile("leejet/MiniMax-H3-GGUF", "qwen3vl_32b_minimax_h3-Q2_K_M.gguf", 13.1)},
                 _H3_ARGS, max_refs=16, vram_gb=12, ref_label="<Picture {n}>",
                 notes="Smaller text encoder, slightly lower prompt accuracy."),
    ImageCatalog("FLUX.3 Image Klein (Q4_K)",
                 {"--diffusion-model": HFFile("leejet/flux-3-image-klein-GGUF", "flux3-image-klein-Q4_K.gguf", 3.5), **_KLEIN_SHARED},
                 _KLEIN_ARGS, max_refs=10, vram_gb=8, notes="Up to 10 reference images: consistent characters."),
    ImageCatalog("FLUX.3 Image Klein (Q8_0)",
                 {"--diffusion-model": HFFile("leejet/flux-3-image-klein-GGUF", "flux3-image-klein-Q8_0.gguf", 6.15), **_KLEIN_SHARED},
                 _KLEIN_ARGS, max_refs=10, vram_gb=12, notes="Better quality, needs more VRAM."),
]


class Cancelled(Exception):
    pass


def download(url: str, dest: Path, progress=None, cancel: threading.Event | None = None, token: str = "") -> Path:
    """Resumable download to dest (via dest.part). progress(done_bytes, total_bytes_or_0)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    done = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "ai_comicmaker"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if done:
        headers["Range"] = f"bytes={done}-"
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 416:  # already complete
            part.replace(dest)
            return dest
        raise
    with r:
        if r.status != 206:  # server ignored the range: start over
            done = 0
        total = int(r.headers.get("Content-Length", 0)) + done if r.headers.get("Content-Length") else 0
        with open(part, "ab" if done else "wb") as f:
            while chunk := r.read(1 << 20):
                if cancel and cancel.is_set():
                    raise Cancelled()
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    part.replace(dest)
    return dest


def extract(archive: Path, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                path = Path(z.extract(info, dest))
                mode = info.external_attr >> 16
                if mode & 0o111:  # zipfile drops the executable bit
                    path.chmod(mode & 0o777)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")


def engine_dir(name: str, root: Path) -> Path:
    return root / "bin" / name / ENGINES[name]["tag"]


def find_engine(name: str, root: Path) -> Path | None:
    exe = ENGINES[name]["exe"] + (".exe" if os_name() == "windows" else "")
    d = engine_dir(name, root)
    return next(d.rglob(exe), None) if d.exists() else None


def release_asset_url(name: str) -> str:
    e = ENGINES[name]
    api = f"https://api.github.com/repos/{e['repo']}/releases/tags/{e['tag']}"
    with urllib.request.urlopen(urllib.request.Request(api, headers={"User-Agent": "ai_comicmaker"}), timeout=30) as r:
        assets = json.load(r)["assets"]
    pattern = e["assets"][os_name()]
    if os_name() != "darwin" and platform.machine().lower() not in ("x86_64", "amd64"):
        raise RuntimeError(f"No prebuilt {name} binary for {platform.machine()}: set the path manually")
    for a in assets:
        if re.search(pattern, a["name"]):
            return a["browser_download_url"]
    raise RuntimeError(f"No asset matching {pattern} in {e['repo']} {e['tag']}")


def install_engine(name: str, root: Path, progress=None, cancel=None) -> Path:
    url = release_asset_url(name)
    tmp = root / "downloads" / url.rsplit("/", 1)[1]
    download(url, tmp, progress, cancel)
    target = engine_dir(name, root)
    shutil.rmtree(target, ignore_errors=True)
    extract(tmp, target)
    tmp.unlink()
    exe = find_engine(name, root)
    if not exe:
        raise RuntimeError(f"{ENGINES[name]['exe']} not found in the downloaded archive")
    return exe


def llm_models_dir(root: Path) -> Path:
    return root / "models" / "llm"


def image_models_dir(root: Path) -> Path:
    return root / "models" / "image"
