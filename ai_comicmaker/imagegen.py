"""stable-diffusion.cpp wrapper: build the sd-cli command line and run it.

Every model family needs different files and sampler settings, so a preset is just the
model-specific arguments (as in the sd.cpp docs). Per-image settings are added here.
"""
import collections
import random
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no console popping up on Windows


@dataclass
class SDPreset:
    name: str
    args: list[str] = field(default_factory=list)  # e.g. ["--diffusion-model", "...", "--vae", "...", "--steps", "8"]
    max_refs: int = 0        # 0 = model does not accept reference images (-r)
    multiple: int = 64       # width/height must be multiples of this
    ref_label: str = "reference image {n}"  # how a prompt names the n-th reference image


def build_args(binary: str, preset: SDPreset, prompt: str, out: Path, width: int, height: int, seed: int,
               refs=(), negative: str = "") -> list[str]:
    cmd = [binary, *preset.args, "-p", prompt, "-W", str(width), "-H", str(height), "-s", str(seed), "-o", str(out)]
    if negative:
        cmd += ["-n", negative]
    for r in list(refs)[:preset.max_refs]:
        cmd += ["-r", str(r)]
    return cmd


def new_seed() -> int:
    return random.randint(0, 2**31 - 1)  # chosen here, not by sd.cpp, so it can be saved


def generate(binary: str, preset: SDPreset, prompt: str, out: Path, width: int, height: int, seed: int | None = None,
             refs=(), negative: str = "", on_output=None, cancel=None) -> Path:
    """Blocking. on_output(line) gets sd-cli progress lines; setting the cancel Event kills the process."""
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_args(binary, preset, prompt, out, width, height, new_seed() if seed is None else seed, refs, negative)
    tail = collections.deque(maxlen=30)
    # text mode turns sd-cli's \r progress updates into lines
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                          creationflags=NO_WINDOW) as proc:
        for line in proc.stdout:
            line = line.strip()
            if line:
                tail.append(line)
                if on_output:
                    on_output(line)
            if cancel and cancel.is_set():
                proc.kill()
                raise InterruptedError("cancelled")
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"sd-cli failed ({proc.returncode}):\n" + "\n".join(tail))
    return out
