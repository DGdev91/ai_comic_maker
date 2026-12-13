"""App settings (providers, image models, language, storage folder), stored as JSON in the config dir."""
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .imagegen import SDPreset
from .llm import LLMConfig
from .resources import config_dir, data_dir, find_engine


@dataclass
class Provider:
    name: str
    kind: str = "local"      # local = llama-server managed by the app | remote = any OpenAI-compatible API
    model_path: str = ""     # local
    ctx: int = 16384         # context size (remote: used to decide when to compact)
    port: int = 8091         # local
    base_url: str = ""       # remote, e.g. https://openrouter.ai/api/v1
    api_key: str = ""        # remote
    model: str = ""          # remote

    def llm_config(self, llama_server: str) -> LLMConfig:
        if self.kind == "remote":
            return LLMConfig(base_url=self.base_url, model=self.model, api_key=self.api_key, ctx=self.ctx)
        return LLMConfig(
            base_url=f"http://127.0.0.1:{self.port}/v1", model="local", ctx=self.ctx,
            server_cmd=[llama_server, "-m", self.model_path, "--host", "127.0.0.1", "--port", str(self.port), "-c", str(self.ctx)],
        )


@dataclass
class Settings:
    language: str = "en"
    storage: str = ""        # folder for engines and models; empty until chosen at first start
    providers: list[Provider] = field(default_factory=lambda: [Provider("Local (llama.cpp)")])
    active_provider: str = "Local (llama.cpp)"
    image_presets: list[SDPreset] = field(default_factory=list)
    active_image: str = ""
    llama_server: str = ""   # override path, empty = managed binary
    sd_cli: str = ""         # override path, empty = managed binary
    hf_token: str = ""
    variants: int = 3        # images generated per request
    export_width: int = 1600  # page width in px for PDF, EPUB and PNG export
    epub_image: str = "jpg"   # jpg (small file) | png (lossless, much bigger)
    jpeg_quality: int = 90

    def provider(self) -> Provider | None:
        return next((p for p in self.providers if p.name == self.active_provider), None)

    def image_preset(self) -> SDPreset | None:
        return next((p for p in self.image_presets if p.name == self.active_image), None)

    def root(self) -> Path:
        return Path(self.storage) if self.storage else data_dir()

    def sd_binary(self) -> str:
        return self.sd_cli or str(find_engine("sd", self.root()) or "sd-cli")

    def llama_binary(self) -> str:
        return self.llama_server or str(find_engine("llama", self.root()) or "llama-server")

    @staticmethod
    def path():
        return config_dir() / "settings.json"

    def save(self):
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        # ponytail: API keys in a user-only file; move to the OS keyring if that is not enough
        os.chmod(p, 0o600)

    @classmethod
    def load(cls) -> "Settings":
        if not cls.path().exists():
            return cls()
        d = json.loads(cls.path().read_text(encoding="utf-8"))
        d["providers"] = [Provider(**p) for p in d.get("providers", [])]
        d["image_presets"] = [SDPreset(**p) for p in d.get("image_presets", [])]
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
