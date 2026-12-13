"""Qt user interface: one tab per phase. All slow work runs in a worker thread (MainWindow.run)."""
import html
import re
import shutil
import threading
from pathlib import Path

from PySide6.QtCore import QFile, QLibraryInfo, QObject, QRectF, QSize, Qt, QTimer, QTranslator, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QIcon, QKeySequence, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView, QGroupBox,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QStackedWidget, QStatusBar,
                               QTableWidget, QTableWidgetItem, QToolButton, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from . import export, imagegen, resources, story
from .i18n import NAMES, languages, set_language, tr
from .llm import LocalServer, chat
from .model import POSITIONS, Balloon, Character, Page, Panel, Project
from .settings import Provider, Settings

CHAR_SIZE = (832, 1216)


_qt_translator = None


def apply_language(code: str):
    """App strings plus Qt's own (OK, Cancel, file dialogs)."""
    global _qt_translator
    set_language(code)
    app = QApplication.instance()
    if _qt_translator:
        app.removeTranslator(_qt_translator)
    _qt_translator = QTranslator(app)
    if _qt_translator.load(f"qtbase_{code}", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(_qt_translator)


def hbox(*widgets):
    lay = QHBoxLayout()
    for w in widgets:
        lay.addWidget(w) if isinstance(w, QWidget) else lay.addLayout(w)
    return lay


def vbox(*widgets):
    lay = QVBoxLayout()
    for w in widgets:
        lay.addWidget(w) if isinstance(w, QWidget) else lay.addLayout(w)
    return lay


def widget(layout):
    w = QWidget()
    w.setLayout(layout)
    return w


def button(text, slot):
    b = QPushButton(text)
    b.clicked.connect(slot)
    return b


def component_label(flag: str) -> str:
    """Name of an image model part, from its sd-cli option."""
    return {"--diffusion-model": tr("Main model (diffusion)"), "--llm": tr("Text encoder"), "--vae": tr("VAE"),
            "--clip_l": "CLIP-L", "--t5xxl": "T5-XXL"}.get(flag, flag)


def choice_label(value: str) -> str:
    """Translated label for a stored balloon kind or position (the stored value stays English)."""
    return {"speech": tr("Speech"), "thought": tr("Thought"), "caption": tr("Caption"), "sfx": tr("Sound effect"),
            "top left": tr("Top left"), "top center": tr("Top center"), "top right": tr("Top right"),
            "middle left": tr("Middle left"), "middle center": tr("Center"), "middle right": tr("Middle right"),
            "bottom left": tr("Bottom left"), "bottom center": tr("Bottom center"),
            "bottom right": tr("Bottom right")}.get(value, value)


def fill_balloon_languages(combo: QComboBox, p: Project):
    """Balloon language choices; the languages that already have text are marked."""
    have = {p.language} | {k for b in p.balloons() for k, v in b.texts.items() if v.strip()}
    combo.blockSignals(True)
    combo.clear()
    for code, name in story.LANGS.items():
        combo.addItem(NAMES.get(code, name) + ("  ✓" if code in have else ""), code)
    combo.setCurrentIndex(max(0, combo.findData(p.language)))
    combo.blockSignals(False)


def preview_tip(path: Path, pm: QPixmap) -> str:
    """Rich-text tooltip showing the image itself: Qt's tooltip is the enlarged preview."""
    k = min(1, 640 / max(pm.width(), pm.height(), 1))
    return f'<img src="{html.escape(str(path))}" width="{int(pm.width() * k)}" height="{int(pm.height() * k)}">'


def fill_thumbnails(lst: "ThumbList", folder: Path, paths: list[str], chosen=None, labels=True):
    lst.blockSignals(True)
    lst.clear()
    lst.x.hide()
    for i, rel in enumerate(paths):
        pm = QPixmap(str(folder / rel))
        item = QListWidgetItem(QIcon(pm), (("★ " if i == chosen else "") + str(i + 1)) if labels else "")
        item.setToolTip(preview_tip(folder / rel, pm))
        lst.addItem(item)
    if chosen is not None and chosen < lst.count():
        lst.setCurrentRow(chosen)
    lst.blockSignals(False)


class ThumbList(QListWidget):
    """Image thumbnails: hovering shows a big preview, the × on the hovered image emits deleted(row)."""
    deleted = Signal(int)

    def __init__(self, size=200):
        super().__init__()
        self.setViewMode(QListWidget.IconMode)
        self.setIconSize(QSize(size, size))
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setMouseTracking(True)
        self.x = QToolButton(self.viewport())
        self.x.setText("✕")
        self.x.setToolTip(tr("Delete"))
        self.x.setStyleSheet("QToolButton { background: rgba(0,0,0,150); color: white; border-radius: 4px; padding: 0 4px; }"
                             "QToolButton:hover { background: #c0392b; }")
        self.x.hide()
        self.x.clicked.connect(lambda: self.deleted.emit(self.x.property("row")))
        self.itemEntered.connect(self.show_x)
        self.viewportEntered.connect(self.x.hide)
        self.verticalScrollBar().valueChanged.connect(self.x.hide)

    def show_x(self, item):
        r = self.visualItemRect(item)
        self.x.move(r.right() - self.x.sizeHint().width() - 2, r.top() + 2)
        self.x.setProperty("row", self.row(item))
        self.x.show()
        self.x.raise_()


def drop_image(folder: Path, images: list[str], i: int, chosen: int | None) -> int | None:
    """Remove images[i] (the file goes to the trash, so it can be recovered) and return the updated chosen index."""
    if not QFile.moveToTrash(str(folder / images[i])):
        (folder / images[i]).unlink(missing_ok=True)  # no trash on this system
    del images[i]
    return None if chosen is None or chosen == i else chosen - (chosen > i)


class Signals(QObject):
    ok = Signal(object)
    err = Signal(str)
    progress = Signal(str)
    item = Signal(object)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.project: Project | None = None
        self.folder: Path | None = None
        self.server: LocalServer | None = None
        self.busy = False
        self.cancel = threading.Event()
        self.setWindowTitle("AI Comic Maker")
        self.resize(1400, 900)
        self.build_ui()
        self.set_project(None, None)
        if not settings.storage:  # first start
            QTimer.singleShot(0, lambda: choose_storage(self, settings) and self.pages[0].refresh())

    def build_ui(self):
        """Tabs, status bar and menu, built with the current language (rebuilt when it changes)."""
        self.tabs = QTabWidget()
        self.pages = [SetupTab(self), StoryTab(self), LayoutTab(self), CharactersTab(self), PanelsTab(self), ExportTab(self)]
        for t, name in zip(self.pages, [tr("Setup"), tr("1 · Story"), tr("2 · Layout"), tr("3 · Characters"),
                                        tr("4 · Panels"), tr("5 · Export")]):
            self.tabs.addTab(t, name)
        self.tabs.currentChanged.connect(lambda i: self.pages[i].refresh())
        self.setCentralWidget(self.tabs)

        self.setStatusBar(QStatusBar())
        self.status = QLabel()
        self.cancel_btn = button(tr("Stop"), self.cancel.set)
        self.cancel_btn.hide()
        self.statusBar().addWidget(self.status, 1)
        self.statusBar().addPermanentWidget(self.cancel_btn)

        self.menuBar().clear()
        menu = self.menuBar().addMenu(tr("&File"))
        for text, slot, key in [(tr("&New project..."), self.new_project, QKeySequence.New),
                                (tr("&Open project..."), self.open_project, QKeySequence.Open),
                                (tr("&Save"), self.save, QKeySequence.Save)]:
            a = QAction(text, self)
            a.setShortcut(key)
            a.triggered.connect(slot)
            menu.addAction(a)

    def retranslate(self):
        tab = self.tabs.currentIndex()
        self.build_ui()
        self.set_project(self.project, self.folder)
        self.tabs.setCurrentIndex(tab)

    # project ---------------------------------------------------------------
    def set_project(self, project, folder):
        self.project, self.folder = project, folder
        for i in range(1, self.tabs.count()):
            self.tabs.setTabEnabled(i, project is not None)
        self.setWindowTitle(f"AI Comic Maker — {project.title}" if project else "AI Comic Maker")
        self.tabs.setCurrentIndex(1 if project else 0)
        self.pages[self.tabs.currentIndex()].refresh()
        self.status.setText("" if project else tr("When the setup is done, create or open a project (buttons at the bottom or File menu)."))

    def switch_language(self, code: str):
        """Show and edit the balloons in another language (Story, Layout and Export tabs)."""
        if self.project and code and code != self.project.language:
            self.project.switch_language(code)
            self.save()
            self.pages[self.tabs.currentIndex()].refresh()

    def new_project(self):
        self.pages[0].save()
        d = QFileDialog.getExistingDirectory(self, tr("Choose an empty folder for the new project"))
        if not d:
            return
        folder = Path(d)
        if (folder / "project.json").exists():
            return QMessageBox.warning(self, tr("Error"), tr("This folder already contains a project."))
        p = Project(title=folder.name, language=self.settings.language)
        p.save(folder)
        self.set_project(p, folder)

    def open_project(self):
        self.pages[0].save()
        d = QFileDialog.getExistingDirectory(self, tr("Open project folder"))
        if d and (Path(d) / "project.json").exists():
            self.set_project(Project.load(Path(d)), Path(d))
        elif d:
            QMessageBox.warning(self, tr("Error"), tr("No project.json in this folder."))

    def save(self):
        if self.project:
            self.project.save(self.folder)
            self.setWindowTitle(f"AI Comic Maker — {self.project.title}")

    # background work -------------------------------------------------------
    def run(self, label, fn, on_ok=lambda r: None, on_item=None):
        """Run fn(signals) in a thread. Only one job at a time: LLM and image models share the GPU."""
        if self.busy:
            return QMessageBox.information(self, tr("Busy"), tr("Wait for the current job to finish, or stop it."))
        self.busy = True
        self.cancel.clear()
        sig = self._sig = Signals()
        sig.progress.connect(self.status.setText)
        sig.ok.connect(lambda r: (self.done(tr("Done.")), on_ok(r)))
        sig.err.connect(self.failed)
        if on_item:
            sig.item.connect(on_item)
        self.status.setText(label)
        self.cancel_btn.show()

        def work():
            try:
                sig.ok.emit(fn(sig))
            except Exception as e:  # shown to the user, never lost
                sig.err.emit(f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    def done(self, text):
        self.busy = False
        self.cancel_btn.hide()
        self.status.setText(text)

    def failed(self, msg):
        self.done(tr("Stopped.") if "cancelled" in msg.lower() else tr("Error."))
        if "cancelled" not in msg.lower():
            QMessageBox.warning(self, tr("Error"), msg)

    def llm(self):
        """LLM config for the active provider; starts the managed llama-server if needed. Worker thread only."""
        p = self.settings.provider()
        if not p:
            raise RuntimeError(tr("No LLM provider configured (Setup tab)."))
        cfg = p.llm_config(self.settings.llama_binary())
        if self.server and self.server.cfg.server_cmd != cfg.server_cmd:
            self.server.stop()
            self.server = None
        if cfg.server_cmd:
            if not Path(p.model_path).is_file():
                raise RuntimeError(tr("Choose a model file for the local provider (Setup tab)."))
            self.server = self.server or LocalServer(cfg)
            self._sig.progress.emit(tr("Loading the language model..."))
            self.server.start()
            self._sig.progress.emit(tr("Thinking..."))
        return cfg

    def free_llm(self):
        if self.server:
            self.server.stop()

    def generate_images(self, jobs, on_item):
        """jobs: list of (target, prompt, refs, width, height, file prefix). Each image is saved as soon as it is made."""
        preset = self.settings.image_preset()
        if not preset:
            return QMessageBox.warning(self, tr("Error"), tr("No image model configured (Setup tab)."))
        binary = self.settings.sd_binary()

        def fn(sig):
            self.free_llm()  # give the whole GPU to the image model
            for i, (target, prompt, refs, w, h, prefix) in enumerate(jobs, 1):
                seed = imagegen.new_seed()
                rel = f"images/{prefix}_{seed}.png"
                imagegen.generate(binary, preset, prompt, self.folder / rel, w, h, seed, refs,
                                  on_output=lambda line: sig.progress.emit(f"[{i}/{len(jobs)}] {line[-120:]}"),
                                  cancel=self.cancel)
                sig.item.emit((target, rel))

        def add(result):
            target, rel = result
            target.variants.append(rel)
            if target.chosen is None:
                target.chosen = len(target.variants) - 1
            self.save()
            on_item()
        self.run(tr("Generating images..."), fn, on_item=add)

    def closeEvent(self, e):
        self.cancel.set()
        self.free_llm()
        self.save()
        super().closeEvent(e)


class SetupTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w, self.s = w, w.settings

        self.lang = QComboBox()
        for code in languages():
            self.lang.addItem(NAMES.get(code, code), code)
        self.lang.setCurrentIndex(max(0, self.lang.findData(self.s.language)))
        self.lang.currentIndexChanged.connect(self.set_language)
        self.storage = QLabel()
        self.storage.setTextInteractionFlags(Qt.TextSelectableByMouse)
        storage_hint = QLabel(tr("Engines and downloaded models are saved here. Models already in this folder (in any subfolder) are found and reused."))
        storage_hint.setWordWrap(True)

        # LLM providers
        self.providers = QComboBox()
        self.providers.currentIndexChanged.connect(self.show_provider)
        self.p_name, self.p_kind = QLineEdit(), QComboBox()
        self.p_kind.addItem(tr("Local (llama.cpp, managed by the app)"), "local")
        self.p_kind.addItem(tr("Remote (OpenAI-compatible API)"), "remote")
        self.p_path, self.p_ctx, self.p_catalog = QLineEdit(), QSpinBox(), QComboBox()
        self.p_ctx.setRange(2048, 262144)
        self.p_ctx.setSingleStep(4096)
        for m in resources.LLM_CATALOG:
            self.p_catalog.addItem(f"{m.name} — {m.size_gb} GB, ~{m.memory_gb} GB RAM+VRAM", m)
        local = QFormLayout()
        local.addRow(tr("Model file (GGUF)"), hbox(self.p_path, button(tr("Use existing file..."), self.browse_model)))
        local.addRow(tr("Or download"), hbox(self.p_catalog, button(tr("Download"), self.download_llm)))
        local.addRow(tr("Context size"), self.p_ctx)
        self.p_url, self.p_key, self.p_model = QLineEdit(), QLineEdit(), QLineEdit()
        self.p_key.setEchoMode(QLineEdit.Password)
        self.p_url.setPlaceholderText("https://openrouter.ai/api/v1")
        remote = QFormLayout()
        remote.addRow(tr("Base URL"), self.p_url)
        remote.addRow(tr("API key"), self.p_key)
        remote.addRow(tr("Model"), self.p_model)
        self.p_stack = QStackedWidget()
        self.p_stack.addWidget(widget(local))
        self.p_stack.addWidget(widget(remote))
        self.p_kind.currentIndexChanged.connect(self.p_stack.setCurrentIndex)
        llm = QFormLayout()
        llm.addRow(tr("Provider"), hbox(self.providers, button(tr("Add"), self.add_provider),
                                        button(tr("Remove"), self.remove_provider)))
        llm.addRow(tr("Name"), self.p_name)
        llm.addRow(tr("Type"), self.p_kind)
        llm.addRow(self.p_stack)
        llm.addRow(button(tr("Test connection"), self.test_llm))
        llm_box = QGroupBox(tr("Language model"))
        llm_box.setLayout(llm)

        # engines
        self.engine_labels = {n: QLabel() for n in resources.ENGINES}
        eng = QFormLayout()
        for n, label in self.engine_labels.items():
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            eng.addRow(resources.ENGINES[n]["exe"], hbox(label, button(tr("Download / update"), lambda _=0, n=n: self.install(n)),
                                                         button(tr("Use existing..."), lambda _=0, n=n: self.existing_engine(n))))
        eng_box = QGroupBox(tr("Engines (Vulkan builds; Metal on macOS)"))
        eng_box.setLayout(eng)

        # image models
        self.presets, self.i_catalog = QComboBox(), QComboBox()
        self.presets.currentIndexChanged.connect(self.show_preset)
        for m in resources.IMAGE_CATALOG:
            size = sum(f.size_gb for f in m.files.values())
            self.i_catalog.addItem(f"{m.name} — {size:.1f} GB, ~{m.vram_gb} GB VRAM", m)
        self.i_catalog.currentIndexChanged.connect(lambda: self.i_notes.setText(tr(self.i_catalog.currentData().notes)))
        self.i_notes = QLabel(tr(resources.IMAGE_CATALOG[0].notes))
        self.i_notes.setWordWrap(True)
        self.i_refs, self.i_label, self.i_args, self.variants = QSpinBox(), QLineEdit(), QPlainTextEdit(), QSpinBox()
        self.i_refs.setRange(0, 16)
        self.variants.setRange(1, 16)
        self.variants.setValue(self.s.variants)
        self.i_args.setPlaceholderText(tr("One sd-cli argument per line, e.g.\n--diffusion-model\n/path/model.gguf"))
        img = QFormLayout()
        img.addRow(tr("Image model"), hbox(self.presets, button(tr("New custom"), self.add_preset),
                                           button(tr("Remove"), self.remove_preset)))
        img.addRow(tr("Catalog"), self.i_catalog)
        img.addRow("", self.i_notes)
        img.addRow("", hbox(button(tr("Download"), self.download_image), button(tr("Use existing files..."), self.existing_image)))
        img.addRow(tr("Max reference images"), self.i_refs)
        img.addRow(tr("Reference image name in prompts"), self.i_label)
        img.addRow(tr("sd-cli arguments"), self.i_args)
        img.addRow(tr("Images per request"), self.variants)
        img_box = QGroupBox(tr("Image model"))
        img_box.setLayout(img)

        storage_box = QGroupBox(tr("Storage folder"))
        storage_box.setLayout(vbox(hbox(self.storage, button(tr("Change..."), self.change_storage)), storage_hint))
        left = vbox(hbox(QLabel(tr("Interface language")), self.lang), storage_box, llm_box, eng_box)
        left.addStretch()
        self.check = QLabel()
        self.check.setWordWrap(True)
        bottom = hbox(self.check, button(tr("Save"), self.save),
                      button(tr("Open project..."), self.w.open_project), button(tr("New project →"), self.w.new_project))
        bottom.setStretch(0, 1)
        columns = QHBoxLayout()
        columns.addLayout(left, 1)
        columns.addWidget(img_box, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(columns, 1)
        lay.addLayout(bottom)
        self.refresh()

    def missing(self) -> list[str]:
        """What still prevents the phases from running, as short names."""
        exists = lambda exe: bool(shutil.which(exe) or Path(exe).is_file())
        out = []
        p = self.s.provider()
        if not p:
            out.append(tr("language model"))
        elif p.kind == "local":
            if not Path(p.model_path).is_file():
                out.append(tr("language model file"))
            if not exists(self.s.llama_binary()):
                out.append("llama-server")
        elif not (p.base_url and p.model):
            out.append(tr("API address and model name"))
        pre = self.s.image_preset()
        if not pre or not pre.args:
            out.append(tr("image model"))
        elif any(a.endswith((".gguf", ".safetensors")) and not Path(a).is_file() for a in pre.args):
            out.append(tr("image model files"))
        if not exists(self.s.sd_binary()):
            out.append("sd-cli")
        return out

    def refresh(self):
        self.storage.setText(str(self.s.root()))
        missing = self.missing()
        self.check.setText(f"<b style='color:#2e7d32'>✓ {tr('Setup complete: create or open a project to start.')}</b>" if not missing
                           else f"<b style='color:#c62828'>{tr('Still missing:')}</b> " + ", ".join(missing))
        for n, label in self.engine_labels.items():
            custom = self.s.llama_server if n == "llama" else self.s.sd_cli
            exe = custom or resources.find_engine(n, self.s.root())
            label.setText(str(exe) if exe else tr("not installed"))
        self.providers.blockSignals(True)
        self.providers.clear()
        self.providers.addItems([p.name for p in self.s.providers])
        self.providers.setCurrentIndex(max(0, self.providers.findText(self.s.active_provider)))
        self.providers.blockSignals(False)
        self.show_provider()
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItems([p.name for p in self.s.image_presets])
        self.presets.setCurrentIndex(max(0, self.presets.findText(self.s.active_image)))
        self.presets.blockSignals(False)
        self.show_preset()

    def set_language(self):
        if self.w.busy:  # running jobs report to the current widgets
            self.lang.blockSignals(True)
            self.lang.setCurrentIndex(max(0, self.lang.findData(self.s.language)))
            self.lang.blockSignals(False)
            return QMessageBox.information(self, tr("Busy"), tr("Wait for the current job to finish, or stop it."))
        self.save()  # keep what was typed in this tab
        self.s.language = self.lang.currentData()
        self.s.save()
        apply_language(self.s.language)
        QTimer.singleShot(0, self.w.retranslate)  # not while this combo box is still handling the signal

    def change_storage(self):
        if choose_storage(self, self.s):
            self.refresh()

    def provider(self) -> Provider | None:
        i = self.providers.currentIndex()
        return self.s.providers[i] if 0 <= i < len(self.s.providers) else None

    def show_provider(self):
        p = self.provider()
        if not p:
            return
        self.s.active_provider = p.name
        self.p_name.setText(p.name)
        self.p_kind.setCurrentIndex(self.p_kind.findData(p.kind))
        self.p_stack.setCurrentIndex(self.p_kind.currentIndex())
        self.p_path.setText(p.model_path)
        self.p_ctx.setValue(p.ctx)
        self.p_url.setText(p.base_url)
        self.p_key.setText(p.api_key)
        self.p_model.setText(p.model)

    def read_provider(self):
        p = self.provider()
        if not p:
            return
        p.name = self.p_name.text().strip() or p.name
        p.kind = self.p_kind.currentData()
        p.model_path, p.ctx = self.p_path.text().strip(), self.p_ctx.value()
        p.base_url, p.api_key, p.model = self.p_url.text().strip(), self.p_key.text().strip(), self.p_model.text().strip()
        self.s.active_provider = p.name

    def add_provider(self):
        self.read_provider()
        n = 1 + len(self.s.providers)
        self.s.providers.append(Provider(f"Provider {n}", kind="remote"))
        self.s.active_provider = f"Provider {n}"
        self.refresh()

    def remove_provider(self):
        if self.provider():
            self.s.providers.remove(self.provider())
            self.s.active_provider = self.s.providers[0].name if self.s.providers else ""
            self.refresh()

    def browse_model(self):
        f, _ = QFileDialog.getOpenFileName(self, tr("Choose a GGUF model"), str(self.s.root()), "GGUF (*.gguf)")
        if f:
            self.p_path.setText(f)

    def existing_engine(self, name):
        exe = resources.ENGINES[name]["exe"]
        f, _ = QFileDialog.getOpenFileName(self, tr("Choose the program:") + f" {exe}")
        if f:
            setattr(self.s, "llama_server" if name == "llama" else "sd_cli", f)
            self.s.save()
            self.refresh()

    def preset(self):
        i = self.presets.currentIndex()
        return self.s.image_presets[i] if 0 <= i < len(self.s.image_presets) else None

    def show_preset(self):
        p = self.preset()
        self.s.active_image = p.name if p else ""
        self.i_refs.setValue(p.max_refs if p else 0)
        self.i_label.setText(p.ref_label if p else "")
        self.i_args.setPlainText("\n".join(p.args) if p else "")

    def read_preset(self):
        p = self.preset()
        if p:
            p.max_refs = self.i_refs.value()
            p.ref_label = self.i_label.text().strip() if "{n}" in self.i_label.text() else "reference image {n}"
            p.args = [a.strip() for a in self.i_args.toPlainText().splitlines() if a.strip()]
        self.s.variants = self.variants.value()

    def add_preset(self):
        self.read_preset()
        name = f"Custom {len(self.s.image_presets) + 1}"
        self.s.image_presets.append(imagegen.SDPreset(name))
        self.s.active_image = name
        self.refresh()

    def remove_preset(self):
        if self.preset():
            self.s.image_presets.remove(self.preset())
            self.s.active_image = self.s.image_presets[0].name if self.s.image_presets else ""
            self.refresh()

    def save(self):
        self.read_provider()
        self.read_preset()
        self.s.save()
        self.refresh()
        self.w.status.setText(tr("Settings saved."))

    def test_llm(self):
        self.save()
        self.w.run(tr("Testing the connection..."),
                   lambda sig: chat(self.w.llm(), [{"role": "user", "content": "Reply with just: OK"}], temperature=0),
                   lambda r: QMessageBox.information(self, tr("Language model"), tr("The model answered:") + f"\n\n{r[:300]}"))

    def _download(self, files, on_ok):
        """files: list of (HFFile, folder). Files already under the storage folder are reused, partial downloads resumed.
        on_ok gets the local paths, in order."""
        root = self.s.root()

        def fn(sig):
            paths = []
            for i, (f, folder) in enumerate(files, 1):
                found = f.find(root)
                if found:
                    paths.append(found)
                    continue
                def progress(done, total, name=f.name):
                    pct = f"{100 * done / total:.0f}%" if total else ""
                    sig.progress.emit(f"[{i}/{len(files)}] {name}: {pct} {done / 1e9:.2f} GB")
                paths.append(resources.download(f.url, folder / f.name, progress, self.w.cancel, self.s.hf_token))
            return paths
        self.w.run(tr("Downloading..."), fn, on_ok)

    def download_llm(self):
        m = self.p_catalog.currentData()
        if QMessageBox.question(self, tr("Download"), tr("Download to:") + f"\n{resources.llm_models_dir(self.s.root())}\n\n"
                                + f"{m.name}, {m.size_gb} GB") != QMessageBox.Yes:
            return

        def ok(paths):
            if len({p.parent for p in paths}) > 1:  # split GGUF: llama.cpp wants the parts side by side
                QMessageBox.warning(self, tr("Error"), tr("The parts of this model are in different folders: move them together."))
            self.p_path.setText(str(paths[0]))
            self.save()
        self._download([(f, resources.llm_models_dir(self.s.root())) for f in m.files], ok)

    def add_catalog_preset(self, m, paths):
        self.read_preset()
        self.s.image_presets = [p for p in self.s.image_presets if p.name != m.name]
        args = [x for flag, path in zip(m.files, paths) for x in (flag, str(path))] + m.args
        self.s.image_presets.append(imagegen.SDPreset(m.name, args, m.max_refs, ref_label=m.ref_label))
        self.s.active_image = m.name
        self.s.save()
        self.refresh()

    def download_image(self):
        m = self.i_catalog.currentData()
        size = sum(f.size_gb for f in m.files.values())
        if QMessageBox.question(self, tr("Download"), tr("Download to:") + f"\n{resources.image_models_dir(self.s.root())}\n\n"
                                + f"{m.name}, {size:.1f} GB") != QMessageBox.Yes:
            return
        self._download([(f, resources.image_models_dir(self.s.root())) for f in m.files.values()],
                       lambda paths: self.add_catalog_preset(m, paths))

    def existing_image(self):
        """Point to model files that are already on disk, anywhere: one row per component."""
        m = self.i_catalog.currentData()
        root = self.s.root()
        current = next((p.args for p in self.s.image_presets if p.name == m.name), [])
        dlg = QDialog(self)
        dlg.setWindowTitle(m.name)
        form = QFormLayout(dlg)
        hint = QLabel(tr("Choose the file for each part of the model. Files already configured or found in the storage folder are filled in."))
        hint.setWordWrap(True)
        form.addRow(hint)
        edits = {}
        order = ["--diffusion-model", "--llm", "--vae"]
        for flag, f in sorted(m.files.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)):
            known = current[current.index(flag) + 1] if flag in current[:-1] else f.find(root)
            edit = QLineEdit(str(known or ""))
            edit.setPlaceholderText(tr("Catalog file:") + " " + f.name)
            edit.setMinimumWidth(520)

            def browse(_=False, edit=edit, flag=flag):
                start = str(Path(edit.text()).parent) if edit.text() else str(root)
                name, _ = QFileDialog.getOpenFileName(dlg, component_label(flag), start,
                                                      tr("Model files") + " (*.gguf *.safetensors);;" + tr("All files") + " (*)")
                if name:
                    edit.setText(name)
            form.addRow(component_label(flag), hbox(edit, button(tr("Browse..."), browse)))
            edits[flag] = edit
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.Accepted:
            return
        paths = [Path(edits[flag].text().strip()) for flag in m.files]  # add_catalog_preset expects catalog order
        missing = [component_label(flag) for flag, p in zip(m.files, paths) if not p.is_file()]
        if missing:
            return QMessageBox.warning(self, tr("Error"), tr("File not found:") + " " + ", ".join(missing))
        self.add_catalog_preset(m, paths)

    def install(self, name):
        def fn(sig):
            return resources.install_engine(name, self.s.root(), lambda d, t: sig.progress.emit(
                f"{name}: {100 * d / t:.0f}%" if t else f"{name}: {d / 1e6:.0f} MB"), self.w.cancel)

        def ok(_):
            setattr(self.s, "llama_server" if name == "llama" else "sd_cli", "")  # back to the managed binary
            self.s.save()
            self.refresh()
        self.w.run(tr("Downloading..."), fn, ok)


def choose_storage(parent, s: Settings) -> bool:
    QMessageBox.information(parent, tr("Storage folder"),
                            tr("Choose the folder where AI Comic Maker keeps its engines and AI models. They can take tens of GB. If you already have models, choose the folder that contains them.") + "\n\n"
                            + tr("Default:") + f" {resources.data_dir()}")
    d = QFileDialog.getExistingDirectory(parent, tr("Storage folder"), str(s.root()))
    if not d and s.storage:
        return False
    s.storage = d or str(resources.data_dir())
    s.save()
    return True


class StoryTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w = w
        self.idea, self.pages, self.reading, self.lang = QPlainTextEdit(), QSpinBox(), QComboBox(), QComboBox()
        self.cols, self.rows, self.style, self.title = QSpinBox(), QSpinBox(), QLineEdit(), QLineEdit()
        self.style.setPlaceholderText(tr("e.g. full-color manga, cel shading, clean lines (empty: chosen by the AI)"))
        self.cols.setRange(1, 6)
        self.rows.setRange(1, 8)
        self.idea.setPlaceholderText(tr("Describe the story you want to tell, even roughly."))
        self.pages.setRange(1, 200)
        self.reading.addItem(tr("Western (left to right)"), False)
        self.reading.addItem(tr("Manga (right to left)"), True)
        form = QFormLayout()
        form.addRow(tr("Title"), self.title)
        form.addRow(tr("Story idea"), self.idea)
        form.addRow(tr("Pages"), self.pages)
        grid = hbox(self.cols, QLabel("×"), self.rows)
        grid.addStretch()
        form.addRow(tr("Page grid (columns x rows)"), grid)
        form.addRow(tr("Reading order"), self.reading)
        form.addRow(tr("Art style"), self.style)
        form.addRow(tr("Balloon language"), self.lang)
        form.addRow(QLabel(tr("The AI suggests a reading order in the chat; the layout uses the one chosen here.")))
        self.log, self.input = QTextBrowser(), QPlainTextEdit()
        self.input.setMaximumHeight(110)
        self.input.setPlaceholderText(tr("Answer the questions, add details..."))
        chat_box = vbox(self.log, self.input,
                        hbox(button(tr("Send"), self.send), button(tr("Restart conversation"), self.reset),
                             button(tr("Compact discussion"), self.compact),
                             button(tr("Generate layout →"), self.layout)))
        lay = QHBoxLayout(self)
        lay.addLayout(form, 2)
        lay.addLayout(chat_box, 3)
        for sig in (self.title.textChanged, self.idea.textChanged, self.style.textChanged, self.pages.valueChanged, self.cols.valueChanged, self.rows.valueChanged,
                    self.reading.currentIndexChanged):
            sig.connect(self.store)
        self.lang.currentIndexChanged.connect(lambda: self.w.switch_language(self.lang.currentData()))

    def refresh(self):
        p = self.w.project
        if not p:
            return
        self._loading = True
        self.title.setText(p.title)
        self.idea.setPlainText(p.idea)
        self.pages.setValue(p.target_pages)
        # panels already drawn must stay inside the grid
        self.cols.setMinimum(max([pn.col + pn.w for pg in p.pages for pn in pg.panels], default=1))
        self.rows.setMinimum(max([pn.row + pn.h for pg in p.pages for pn in pg.panels], default=1))
        self.cols.setValue(p.cols)
        self.rows.setValue(p.rows)
        self.reading.setCurrentIndex(int(p.rtl))
        fill_balloon_languages(self.lang, p)
        self.style.setText(p.style)
        self._loading = False
        self.show_chat()

    def store(self):
        p = self.w.project
        if not p or getattr(self, "_loading", False):
            return
        p.idea, p.target_pages, p.style = self.idea.toPlainText(), self.pages.value(), self.style.text().strip()
        if p.title != self.title.text().strip():
            p.title = self.title.text().strip()
            self.w.setWindowTitle(f"AI Comic Maker — {p.title}")
        rtl = self.reading.currentData()
        if rtl != p.rtl and not p.pages:  # suggest the usual grid for the chosen style
            self._loading = True
            self.cols.setValue(2)
            self.rows.setValue(4 if rtl else 3)
            self._loading = False
        p.cols, p.rows = self.cols.value(), self.rows.value()
        p.rtl = rtl

    def show_chat(self):
        msgs = [(tr("You") if m["role"] == "user" else tr("AI"), m["content"]) for m in self.w.project.chat]
        self.log.setHtml("".join(f"<p><b>{who}:</b><br>{html.escape(text).replace(chr(10), '<br>')}</p>"
                                 for who, text in msgs))
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def send(self):
        p = self.w.project
        self.store()
        if not p.idea.strip():
            return QMessageBox.information(self, tr("Story"), tr("Write the story idea first."))
        text = self.input.toPlainText().strip()
        if p.chat and not text:
            return
        if text:
            p.chat.append({"role": "user", "content": text})
            self.input.clear()
        self.show_chat()

        def ok(reply):
            p.chat.append({"role": "assistant", "content": reply})
            self.w.save()
            self.show_chat()
        def ask(sig):
            cfg = self.w.llm()
            if story.compact(cfg, p):  # long discussion: older messages become a summary, like /compact
                sig.progress.emit(tr("Thinking..."))
            return chat(cfg, story.interview_messages(p))
        self.w.run(tr("Thinking..."), ask, ok)

    def compact(self):
        p = self.w.project
        if len(p.chat) < 3:
            return
        self.w.run(tr("Summarizing the discussion..."), lambda sig: story.compact(self.w.llm(), p, force=True),
                   lambda r: (self.w.save(), self.show_chat()))

    def reset(self):
        self.w.project.chat = []
        self.show_chat()

    def layout(self):
        p = self.w.project
        self.store()
        if not p.idea.strip():
            return QMessageBox.information(self, tr("Story"), tr("Write the story idea first."))
        if p.pages and QMessageBox.question(self, tr("Layout"), tr("Replace the current layout?")) != QMessageBox.Yes:
            return

        def ok(errors):
            self.w.save()
            if errors:
                QMessageBox.warning(self, tr("Layout"), tr("The layout has problems, fix them by hand:") + "\n" + "\n".join(errors))
            self.w.tabs.setCurrentIndex(2)
        self.w.run(tr("Writing the script and layout..."), lambda sig: story.generate_layout(self.w.llm(), p, sig.progress.emit), ok)


class LayoutTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w = w
        self.page_i, self.panel_i = 0, 0
        self._loading = False
        self.page_list = QListWidget()
        self.page_list.currentRowChanged.connect(self.select_page)
        left = vbox(QLabel(tr("Pages")), self.page_list,
                    hbox(button(tr("Add"), self.add_page), button(tr("Remove"), self.remove_page)),
                    hbox(button("↑", lambda: self.move_page(-1)), button("↓", lambda: self.move_page(1))))
        self.scene = QGraphicsScene()
        self.scene.selectionChanged.connect(self.scene_selected)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.Antialiasing)
        self.errors = QLabel()
        self.errors.setStyleSheet("color: #c0392b")
        self.errors.setWordWrap(True)

        self.col, self.row, self.cw, self.ch = (QSpinBox() for _ in range(4))
        for s in (self.col, self.row, self.cw, self.ch):
            s.valueChanged.connect(self.store_geometry)
        self.prompt = QPlainTextEdit()
        self.prompt.textChanged.connect(self.store_prompt)
        self.insert_tag = QComboBox()
        self.insert_tag.activated.connect(self.tag_inserted)
        self.balloons = QTableWidget(0, 4)
        self.balloons.setHorizontalHeaderLabels([tr("Kind"), tr("Speaker"), tr("Text"), tr("Position")])
        self.balloons.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.balloons.itemChanged.connect(self.store_balloons)
        self.lang = QComboBox()
        self.lang.currentIndexChanged.connect(lambda: self.w.switch_language(self.lang.currentData()))
        geo = QFormLayout()
        geo.addRow(tr("Column / row"), hbox(self.col, self.row))
        geo.addRow(tr("Width / height (cells)"), hbox(self.cw, self.ch))
        right = vbox(hbox(button(tr("Add panel"), self.add_panel), button(tr("Remove panel"), self.remove_panel)),
                     geo, QLabel(tr("Image prompt (English works best; characters as @Name)")), self.prompt,
                     hbox(QLabel(tr("Insert character")), self.insert_tag),
                     QLabel(tr("Balloons: speech and thought balloons are drawn empty by the image model at their position, then lettered")),
                     hbox(QLabel(tr("Balloon language")), self.lang, button(tr("Translate with AI..."), self.translate)),
                     self.balloons,
                     hbox(button(tr("Add balloon"), self.add_balloon), button(tr("Remove balloon"), self.remove_balloon)))
        split = QSplitter()
        split.addWidget(widget(left))
        split.addWidget(widget(vbox(self.view, self.errors)))
        split.addWidget(widget(right))
        split.setSizes([150, 600, 450])
        QVBoxLayout(self).addWidget(split)

    @property
    def page(self) -> Page | None:
        pages = self.w.project.pages
        return pages[self.page_i] if 0 <= self.page_i < len(pages) else None

    @property
    def panel(self) -> Panel | None:
        pg = self.page
        return pg.panels[self.panel_i] if pg and 0 <= self.panel_i < len(pg.panels) else None

    def refresh(self):
        p = self.w.project
        if not p:
            return
        self.page_list.blockSignals(True)
        self.page_list.clear()
        self.page_list.addItems([tr("Page") + f" {i + 1}" for i in range(len(p.pages))])
        self.page_i = max(0, min(self.page_i, len(p.pages) - 1))
        self.page_list.setCurrentRow(self.page_i)
        self.page_list.blockSignals(False)
        for s, top in ((self.col, p.cols - 1), (self.row, p.rows - 1), (self.cw, p.cols), (self.ch, p.rows)):
            s.blockSignals(True)
            s.setRange(0 if s in (self.col, self.row) else 1, top)
            s.blockSignals(False)
        fill_balloon_languages(self.lang, p)
        self.insert_tag.clear()
        self.insert_tag.addItems([f"@{c.name}" for c in p.characters])
        self.draw()
        self.show_panel()

    def select_page(self, i):
        self.page_i, self.panel_i = i, 0
        self.draw()
        self.show_panel()

    def draw(self):
        self.scene.blockSignals(True)
        self.scene.clear()
        p, page = self.w.project, self.page
        W = 400
        H = W * p.page_ratio
        self.scene.addRect(0, 0, W, H, QPen(Qt.gray), QBrush(Qt.white))
        if page:
            order = {id(x): n for n, x in enumerate(p.reading_order(page), 1)}
            for i, panel in enumerate(page.panels):
                r = export.panel_rect(p, panel, W, H)
                item = QGraphicsRectItem(r)
                item.setPen(QPen(Qt.black, 2))
                item.setBrush(QBrush(QColor(100, 160, 255, 90) if i == self.panel_i else QColor(240, 240, 240)))
                item.setFlag(QGraphicsRectItem.ItemIsSelectable)
                item.setFlag(QGraphicsRectItem.ItemClipsChildrenToShape)
                item.setData(0, i)
                self.scene.addItem(item)
                label = QGraphicsSimpleTextItem(f"{order[id(panel)]}. {panel.prompt[:40]}", item)
                label.setFont(QFont("", 7))
                label.setPos(r.left() + 4, r.top() + 4)
            self.errors.setText("\n".join(p.validate_page(page)))
        self.scene.blockSignals(False)
        self.view.fitInView(QRectF(-10, -10, W + 20, H + 20), Qt.KeepAspectRatio)

    def scene_selected(self):
        items = self.scene.selectedItems()
        if items and items[0].data(0) is not None:
            self.panel_i = items[0].data(0)
            self.show_panel()
            # redraw after the click is handled: clearing the scene now deletes the item Qt is delivering it to
            QTimer.singleShot(0, self.draw)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.w.project:
            self.draw()

    def show_panel(self):
        pn = self.panel
        self._loading = True
        for s, v in ((self.col, pn.col if pn else 0), (self.row, pn.row if pn else 0),
                     (self.cw, pn.w if pn else 1), (self.ch, pn.h if pn else 1)):
            s.setValue(v)
        self.prompt.setPlainText(pn.prompt if pn else "")
        self.balloons.setRowCount(0)
        for b in pn.balloons if pn else []:
            r = self.balloons.rowCount()
            self.balloons.insertRow(r)
            for c, (options, value) in ((0, (story.KINDS, b.kind)), (3, (list(POSITIONS), b.position))):
                combo = QComboBox()
                for o in options:
                    combo.addItem(choice_label(o), o)
                combo.setCurrentIndex(max(0, combo.findData(value)))
                combo.currentIndexChanged.connect(self.store_balloons)
                self.balloons.setCellWidget(r, c, combo)
            self.balloons.setItem(r, 1, QTableWidgetItem(b.speaker))
            self.balloons.setItem(r, 2, QTableWidgetItem(b.text))
        self._loading = False

    def store_geometry(self):
        pn = self.panel
        if pn and not self._loading:
            pn.col, pn.row, pn.w, pn.h = self.col.value(), self.row.value(), self.cw.value(), self.ch.value()
            self.draw()

    def store_prompt(self):
        if self.panel and not self._loading:
            self.panel.prompt = self.prompt.toPlainText()

    def tag_inserted(self):
        self.prompt.insertPlainText(self.insert_tag.currentText() + " ")

    def store_balloons(self):
        pn = self.panel
        if not pn or self._loading:
            return
        cell = lambda r, c: (self.balloons.item(r, c).text() if self.balloons.item(r, c) else "").strip()
        combo = lambda r, c: self.balloons.cellWidget(r, c).currentData()
        for r, b in enumerate(pn.balloons):  # in place: the texts in the other languages stay
            b.text, b.speaker, b.kind, b.position = cell(r, 2), cell(r, 1), combo(r, 0), combo(r, 3)

    def translate(self):
        p = self.w.project
        if not any(b.text.strip() for b in p.balloons()):
            return QMessageBox.information(self, tr("Translate with AI..."), tr("The balloons have no text in this language."))
        codes = [c for c in story.LANGS if c != p.language]
        names = [NAMES.get(c, story.LANGS[c]) for c in codes]
        name, chosen = QInputDialog.getItem(self, tr("Translate with AI..."), tr("Translate the balloons into:"), names, 0, False)
        if not chosen:
            return
        dst = codes[names.index(name)]
        if any(b.texts.get(dst, "").strip() for b in p.balloons()) and QMessageBox.question(
                self, tr("Translate with AI..."), tr("This language already has text: replace it?")) != QMessageBox.Yes:
            return

        def done(pairs):
            p.switch_language(dst)
            for b, text in pairs:
                b.text = text
            self.w.save()
            self.refresh()
        self.w.run(tr("Translating..."), lambda sig: story.translate(self.w.llm(), p, dst, sig.progress.emit), done)

    def add_balloon(self):
        if self.panel:
            self.panel.balloons.append(Balloon("..."))
            story.spread_positions(self.panel)
            self.show_panel()

    def remove_balloon(self):
        r = self.balloons.currentRow()
        if self.panel and 0 <= r < len(self.panel.balloons):
            del self.panel.balloons[r]
            self.show_panel()

    def add_panel(self):
        if self.page is None:
            self.add_page()
        p = self.w.project
        free = [(c, r) for r in range(p.rows) for c in range(p.cols)
                if not any((c, r) in x.cells() for x in self.page.panels)]
        c, r = free[0] if free else (0, 0)
        self.page.panels.append(Panel(c, r))
        self.panel_i = len(self.page.panels) - 1
        self.draw()
        self.show_panel()

    def remove_panel(self):
        if self.panel:
            del self.page.panels[self.panel_i]
            self.panel_i = max(0, self.panel_i - 1)
            self.draw()
            self.show_panel()

    def add_page(self):
        p = self.w.project
        p.pages.insert(self.page_i + 1, Page([Panel(c, r) for r in range(p.rows) for c in range(p.cols)]))
        self.page_i += 1 if len(p.pages) > 1 else 0
        self.refresh()

    def remove_page(self):
        if self.page and QMessageBox.question(self, tr("Layout"), tr("Remove this page?")) == QMessageBox.Yes:
            del self.w.project.pages[self.page_i]
            self.page_i = max(0, self.page_i - 1)
            self.refresh()

    def move_page(self, d):
        pages, i = self.w.project.pages, self.page_i
        if 0 <= i + d < len(pages):
            pages[i], pages[i + d] = pages[i + d], pages[i]
            self.page_i += d
            self.refresh()


class CharactersTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w = w
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(lambda _: self.show_item())
        left = vbox(QLabel(tr("Characters")), self.lst,
                    hbox(button(tr("Add"), self.add), button(tr("Remove"), self.remove)))
        self.name, self.desc, self.prompt = QLineEdit(), QPlainTextEdit(), QPlainTextEdit()
        self.name.editingFinished.connect(self.rename)
        self.desc.textChanged.connect(self.store)
        self.prompt.textChanged.connect(self.store)
        self.desc.setMaximumHeight(120)
        self.prompt.setMaximumHeight(120)
        self.refs = ThumbList(80)
        self.refs.deleted.connect(self.delete_ref)
        self.refs.setMaximumHeight(110)
        self.variants = ThumbList()
        self.variants.currentRowChanged.connect(self.choose)
        self.variants.deleted.connect(self.delete_variant)
        form = QFormLayout()
        form.addRow(tr("Tag"), self.name)
        form.addRow(tr("Description"), self.desc)
        form.addRow(tr("Your reference images (optional)"),
                    vbox(self.refs, hbox(button(tr("Add images..."), self.add_refs), button(tr("Remove"), self.remove_ref))))
        form.addRow(tr("Image prompt"), vbox(self.prompt, hbox(button(tr("Write the prompt with AI"), self.refine),
                                                          button(tr("Write the prompts for all with AI"), self.refine_all))))
        right = vbox(form, hbox(button(tr("Generate images"), self.generate), button(tr("Generate for all without an image"), self.generate_all)),
                     QLabel(tr("Results: click the one to use as reference in the panels (★).")), self.variants)
        split = QSplitter()
        split.addWidget(widget(left))
        split.addWidget(widget(right))
        split.setSizes([200, 1000])
        QVBoxLayout(self).addWidget(split)
        self._loading = False

    @property
    def ch(self) -> Character | None:
        i, chars = self.lst.currentRow(), self.w.project.characters
        return chars[i] if 0 <= i < len(chars) else None

    def refresh(self):
        if not self.w.project:
            return
        row = max(0, self.lst.currentRow())
        self.lst.blockSignals(True)
        self.lst.clear()
        for c in self.w.project.characters:
            self.lst.addItem(("★ " if c.chosen is not None else "") + c.name)
        self.lst.setCurrentRow(min(row, self.lst.count() - 1))
        self.lst.blockSignals(False)
        self.show_item()

    def show_item(self):
        c = self.ch
        self._loading = True
        self.name.setText(c.name if c else "")
        self.desc.setPlainText(c.description if c else "")
        self.prompt.setPlainText(c.prompt if c else "")
        fill_thumbnails(self.refs, self.w.folder, c.refs if c else [], labels=False)
        fill_thumbnails(self.variants, self.w.folder, c.variants if c else [], c.chosen if c else None)
        self._loading = False

    def store(self):
        if self.ch and not self._loading:
            self.ch.description, self.ch.prompt = self.desc.toPlainText(), self.prompt.toPlainText()

    def rename(self):
        c, new = self.ch, re.sub(r"\W", "_", self.name.text().strip())
        if not c or not new or new == c.name:
            return
        if self.w.project.character(new):
            self.name.setText(c.name)
            return QMessageBox.warning(self, tr("Error"), tr("A character with this tag already exists."))
        for page in self.w.project.pages:  # keep the @tags in the prompts in sync
            for pn in page.panels:
                pn.prompt = re.sub(rf"@{re.escape(c.name)}\b", f"@{new}", pn.prompt)
        c.name = new
        self.refresh()

    def add(self):
        n = len(self.w.project.characters) + 1
        self.w.project.characters.append(Character(f"Character{n}"))
        self.refresh()
        self.lst.setCurrentRow(self.lst.count() - 1)

    def remove(self):
        if self.ch:
            self.w.project.characters.remove(self.ch)
            self.refresh()

    def add_refs(self):
        files, _ = QFileDialog.getOpenFileNames(self, tr("Reference images"), "", tr("Images") + " (*.png *.jpg *.jpeg *.webp)")
        if not self.ch:
            return
        for f in files:  # copy into the project so it stays self-contained
            dest = self.w.folder / "refs" / f"{self.ch.name}_{Path(f).name}"
            dest.parent.mkdir(exist_ok=True)
            shutil.copy(f, dest)
            self.ch.refs.append(dest.relative_to(self.w.folder).as_posix())
        self.show_item()

    def remove_ref(self):
        r = self.refs.currentRow()
        if self.ch and 0 <= r < len(self.ch.refs):
            del self.ch.refs[r]
            self.show_item()

    def delete_variant(self, i):
        if self.ch and 0 <= i < len(self.ch.variants):
            self.ch.chosen = drop_image(self.w.folder, self.ch.variants, i, self.ch.chosen)
            self.w.save()
            self.refresh()

    def delete_ref(self, i):
        if self.ch and 0 <= i < len(self.ch.refs):
            drop_image(self.w.folder, self.ch.refs, i, None)
            self.w.save()
            self.show_item()

    def choose(self, i):
        if self.ch and not self._loading and 0 <= i < len(self.ch.variants):
            self.ch.chosen = i
            self.w.save()
            self.refresh()

    def refine(self):
        c = self.ch
        if not c:
            return

        def ok(text):
            c.prompt = text
            self.w.save()
            self.show_item()
        self.w.run(tr("Writing the prompt..."), lambda sig: story.refine_character(self.w.llm(), self.w.project, c), ok)

    def refine_all(self):
        chars = list(self.w.project.characters)
        if not chars or (any(c.prompt for c in chars) and QMessageBox.question(
                self, tr("Characters"), tr("Replace the prompts already written?")) != QMessageBox.Yes):
            return

        def work(sig):
            cfg = self.w.llm()
            for i, c in enumerate(chars, 1):
                sig.progress.emit(f"[{i}/{len(chars)}] " + tr("Writing the prompt...") + f" {c.name}")
                c.prompt = story.refine_character(cfg, self.w.project, c)

        self.w.run(tr("Writing the prompt..."), work, lambda r: (self.w.save(), self.show_item()))

    def jobs(self, chars):
        out = []
        for c in chars:
            preset = self.w.settings.image_preset()
            prompt, refs = story.character_image_prompt(self.w.project, self.w.folder, c,
                                                        preset.ref_label if preset else "reference image {n}")
            out += [(c, prompt, refs, *CHAR_SIZE, f"characters/{c.name}")] * self.w.settings.variants
        return out

    def generate(self):
        if self.ch:
            self.w.generate_images(self.jobs([self.ch]), self.refresh)

    def generate_all(self):
        self.w.generate_images(self.jobs([c for c in self.w.project.characters if not c.variants]), self.refresh)


class PanelsTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w = w
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(lambda _: self.show_item())
        self.prompt = QPlainTextEdit()
        self.prompt.setMaximumHeight(120)
        self.prompt.textChanged.connect(self.store)
        self.final = QLabel()
        self.final.setWordWrap(True)
        self.final.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.variants = ThumbList()
        self.variants.currentRowChanged.connect(self.choose)
        self.variants.deleted.connect(self.delete_variant)
        right = vbox(QLabel(tr("Image prompt")), self.prompt, self.final,
                     hbox(button(tr("Generate images"), self.generate), button(tr("Generate all missing panels"), self.generate_missing)),
                     QLabel(tr("Results: click the one to use in the comic (★).")), self.variants)
        split = QSplitter()
        split.addWidget(widget(vbox(QLabel(tr("Panels in reading order")), self.lst)))
        split.addWidget(widget(right))
        split.setSizes([250, 950])
        QVBoxLayout(self).addWidget(split)
        self._loading = False
        self.items: list[tuple[int, Panel]] = []

    def refresh(self):
        p = self.w.project
        if not p:
            return
        self.items = [(i, pn) for i, page in enumerate(p.pages) for pn in p.reading_order(page)]
        row = max(0, self.lst.currentRow())
        self.lst.blockSignals(True)
        self.lst.clear()
        for i, pn in self.items:
            mark = "★" if pn.chosen is not None else "·"
            self.lst.addItem(f"{mark} {tr('Page')} {i + 1} — {pn.prompt[:50]}")
        self.lst.setCurrentRow(min(row, self.lst.count() - 1))
        self.lst.blockSignals(False)
        self.show_item()

    @property
    def panel(self) -> Panel | None:
        r = self.lst.currentRow()
        return self.items[r][1] if 0 <= r < len(self.items) else None

    def job(self, pn: Panel, page_i: int):
        p, preset = self.w.project, self.w.settings.image_preset()
        prompt, refs = story.panel_image_prompt(p, self.w.folder, pn, preset.max_refs if preset else 0,
                                                preset.ref_label if preset else "reference image {n}")
        w, h = p.panel_size(pn, multiple=preset.multiple if preset else 64)
        return pn, prompt, refs, w, h, f"panels/p{page_i + 1}"

    def show_item(self):
        pn = self.panel
        self._loading = True
        self.prompt.setPlainText(pn.prompt if pn else "")
        self._loading = False
        self.show_final()
        fill_thumbnails(self.variants, self.w.folder, pn.variants if pn else [], pn.chosen if pn else None)

    def show_final(self):
        pn = self.panel
        if not pn:
            return self.final.setText("")
        _, prompt, refs, w, h, _ = self.job(pn, 0)
        refs_txt = ", ".join(r.name for r in refs) or tr("none")
        self.final.setText(f"<small><b>{tr('Sent to the image model')}</b> ({w}x{h}, "
                           f"{tr('references')}: {html.escape(refs_txt)}):<br>{html.escape(prompt)}</small>")
        drawn = [b for b in pn.balloons if b.kind in ("speech", "thought")]
        if drawn and pn.chosen is not None:
            n = len(export.place_balloons(pn, self.w.folder / pn.variants[pn.chosen]))
            color = "#27ae60" if n == len(drawn) else "#c0392b"
            self.final.setText(self.final.text() + f"<br><b style='color:{color}'>{tr('Balloons found in the chosen image:')} "
                               f"{n}/{len(drawn)}</b>" + ("" if n == len(drawn) else
                                                          " — " + tr("the missing ones are drawn by the app; regenerate to retry.")))

    def store(self):
        if self.panel and not self._loading:
            self.panel.prompt = self.prompt.toPlainText()
            self.show_final()

    def delete_variant(self, i):
        pn = self.panel
        if pn and 0 <= i < len(pn.variants):
            pn.chosen = drop_image(self.w.folder, pn.variants, i, pn.chosen)
            self.w.save()
            self.refresh()

    def choose(self, i):
        pn = self.panel
        if pn and 0 <= i < len(pn.variants) and i != pn.chosen:
            pn.chosen = i
            self.w.save()
            self.refresh()

    def generate(self):
        r = self.lst.currentRow()
        if self.panel:
            self.w.generate_images([self.job(self.panel, self.items[r][0])] * self.w.settings.variants, self.refresh)

    def generate_missing(self):
        jobs = [self.job(pn, i) for i, pn in self.items if not pn.variants]
        if jobs:
            self.w.generate_images(jobs, self.refresh)


class ExportTab(QWidget):
    def __init__(self, w: MainWindow):
        super().__init__()
        self.w = w
        self.page = QSpinBox()
        self.page.valueChanged.connect(self.refresh)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(300, 400)
        self.lang = QComboBox()
        self.lang.currentIndexChanged.connect(lambda: self.w.switch_language(self.lang.currentData()))
        lay = QVBoxLayout(self)
        lay.addLayout(hbox(QLabel(tr("Page")), self.page, QLabel(tr("Balloon language")), self.lang,
                           button(tr("Export PDF..."), self.pdf),
                           button(tr("Export EPUB..."), self.epub), button(tr("Export PNG..."), self.png),
                           button(tr("Advanced..."), self.advanced)))
        lay.addWidget(self.preview, 1)

    def refresh(self):
        p = self.w.project
        if not p or not p.pages:
            return self.preview.setText(tr("No pages yet."))
        fill_balloon_languages(self.lang, p)
        self.page.blockSignals(True)
        self.page.setRange(1, len(p.pages))
        self.page.blockSignals(False)
        img = export.render_page(p, self.w.folder, p.pages[self.page.value() - 1], 1000)
        self.preview.setPixmap(QPixmap.fromImage(img).scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _ready(self) -> bool:
        p = self.w.project
        missing = sum(pn.chosen is None for page in p.pages for pn in page.panels)
        if missing and QMessageBox.question(self, tr("Export"), tr("Panels without an image:") + f" {missing}. " + tr("Export anyway?")) != QMessageBox.Yes:
            return False
        empty = sum(not b.text.strip() for b in p.balloons())
        return not empty or QMessageBox.question(
            self, tr("Export"), tr("Balloons without text:") + f" {empty}. " + tr("Export anyway?")) == QMessageBox.Yes

    def _write(self, fn, out: str):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            s = self.w.settings
            fn(self.w.project, self.w.folder, Path(out), width=s.export_width, image=s.epub_image, quality=s.jpeg_quality)
        except OSError as e:
            return QMessageBox.warning(self, tr("Error"), str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self.w.status.setText(tr("Saved:") + f" {out}")

    def _export(self, fn, ext):
        p = self.w.project
        if self._ready():
            out, _ = QFileDialog.getSaveFileName(self, tr("Export"), str(self.w.folder / f"{p.title} ({p.language}).{ext}"), f"*.{ext}")
            if out:
                self._write(fn, out)

    def advanced(self):
        s = self.w.settings
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Advanced export settings"))
        width, image, quality = QSpinBox(), QComboBox(), QSpinBox()
        width.setRange(800, 4000)
        width.setSingleStep(100)
        width.setSuffix(" px")
        width.setValue(s.export_width)
        image.addItem(tr("JPEG (smaller file)"), "jpg")
        image.addItem(tr("PNG (lossless, much bigger file)"), "png")
        image.setCurrentIndex(max(0, image.findData(s.epub_image)))
        quality.setRange(50, 100)
        quality.setValue(s.jpeg_quality)
        image.currentIndexChanged.connect(lambda: quality.setEnabled(image.currentData() == "jpg"))
        quality.setEnabled(s.epub_image == "jpg")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form = QFormLayout(dlg)
        form.addRow(tr("Page width (PDF, EPUB, PNG)"), width)
        form.addRow(tr("EPUB images"), image)
        form.addRow(tr("JPEG quality"), quality)
        form.addRow(buttons)
        if dlg.exec() == QDialog.Accepted:
            s.export_width, s.epub_image, s.jpeg_quality = width.value(), image.currentData(), quality.value()
            s.save()

    def png(self):
        if self._ready():
            out = QFileDialog.getExistingDirectory(self, tr("Choose a folder for the page images"), str(self.w.folder))
            if out:
                self._write(export.export_png, out)

    def pdf(self):
        self._export(export.export_pdf, "pdf")

    def epub(self):
        self._export(export.export_epub, "epub")
