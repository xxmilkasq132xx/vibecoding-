"""PCHub - лаунчер ПК-ігор для Android і десктопу (Kivy).

Android: запускає ігри через встановлений Winlator (пакет можна змінити в налаштуваннях).
ПК: запускає через Wine / Proton / нативно.
"""
import colorsys
import hashlib
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from kivy.app import App
from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.metrics import dp, sp
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.spinner import Spinner
from kivy.uix.textinput import TextInput
from kivy.utils import get_color_from_hex as hx, platform

BG = "#0E1017"
SURFACE = "#181B26"
SURFACE2 = "#222636"
ACCENT = "#7C5CFF"
TEXT = "#EEF0F8"
MUTED = "#8B90A7"
DANGER = "#E5484D"

Window.clearcolor = hx(BG)
IS_ANDROID = platform == "android"
# Pydroid та інші оболонки: беремо загальну пам'ять телефона, якщо вона є
STORAGE_ROOT = Path("/storage/emulated/0") if Path("/storage/emulated/0").exists() else Path.home()
RUNNERS = ["winlator"] if IS_ANDROID else ["wine", "proton", "native"]


# ---------- маленький набір стилізованих віджетів ----------
def paint(w, rgba, radius=18):
    with w.canvas.before:
        w._col = Color(*rgba)
        w._rect = RoundedRectangle(pos=w.pos, size=w.size, radius=[dp(radius)])

    def upd(*_):
        w._rect.pos, w._rect.size = w.pos, w.size

    w.bind(pos=upd, size=upd)


class Card(BoxLayout):
    def __init__(self, color=SURFACE, radius=18, **kw):
        super().__init__(**kw)
        paint(self, hx(color), radius)


class CardBtn(ButtonBehavior, BoxLayout):
    def __init__(self, color=SURFACE, **kw):
        super().__init__(**kw)
        self._base = hx(color)
        paint(self, self._base)
        self.bind(state=lambda w, s: setattr(
            w._col, "rgba", hx(SURFACE2) if s == "down" else w._base))


class Btn(Button):
    def __init__(self, text, color=SURFACE2, fg=TEXT, **kw):
        super().__init__(text=text, background_normal="", background_color=(0, 0, 0, 0),
                         color=hx(fg), font_size=sp(15), bold=True, **kw)
        self._base = hx(color)
        paint(self, self._base, 14)
        self.bind(state=lambda w, s: setattr(
            w._col, "rgba", [c * 0.8 for c in w._base[:3]] + [1] if s == "down" else w._base))


def label(text, size=14, color=TEXT, bold=False, align="left", **kw):
    lb = Label(text=text, font_size=sp(size), color=hx(color), bold=bold,
               halign=align, valign="middle", shorten=True, shorten_from="right", **kw)
    lb.bind(size=lambda w, s: setattr(w, "text_size", s))
    return lb


def field(text="", hint=""):
    return TextInput(text=text, hint_text=hint, multiline=False, size_hint_y=None,
                     height=dp(46), padding=[dp(12), dp(13)], font_size=sp(15),
                     background_normal="", background_active="",
                     background_color=hx(SURFACE2), foreground_color=hx(TEXT),
                     hint_text_color=hx(MUTED), cursor_color=hx(ACCENT))


def cover_color(name):
    h = int(hashlib.md5(name.encode()).hexdigest()[:4], 16) / 65535
    r, g, b = colorsys.hsv_to_rgb(h, 0.55, 0.62)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def popup(title, content, height=0.7):
    p = Popup(title="", separator_height=0, size_hint=(0.92, height),
              background="", background_color=hx(SURFACE), auto_dismiss=True,
              content=content)
    p.open()
    return p


def has_all_files():
    """True, якщо на Android є доступ до всіх файлів (або це не Android 11+)."""
    try:
        from android import api_version
        if api_version < 30:
            return True
        from jnius import autoclass
        return bool(autoclass("android.os.Environment").isExternalStorageManager())
    except Exception:  # noqa: BLE001
        return True


# ---------- власний файловий оглядач (без зовнішніх залежностей) ----------
class FileBrowser(BoxLayout):
    def __init__(self, on_pick, **kw):
        super().__init__(orientation="vertical", spacing=dp(8), padding=dp(12), **kw)
        self.on_pick = on_pick
        self.popup = None
        self.path = STORAGE_ROOT
        if not self.path.exists():
            self.path = Path("/")

        self.add_widget(label("Вибери файл гри", 20, bold=True, size_hint_y=None, height=dp(32)))
        self.path_lb = label("", 12, MUTED, size_hint_y=None, height=dp(20))
        self.add_widget(self.path_lb)

        bar = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(6))
        bar.add_widget(Btn("Вгору", on_release=lambda *_: self.go(self.path.parent)))
        bar.add_widget(Btn("Пам'ять", on_release=lambda *_: self.go(
            STORAGE_ROOT)))
        bar.add_widget(Btn("Завантаж.", on_release=lambda *_: self.go(
            (STORAGE_ROOT) / "Download")))
        self.add_widget(bar)

        scroll = ScrollView(bar_width=dp(3))
        self.list = GridLayout(cols=1, size_hint_y=None, spacing=dp(6))
        self.list.bind(minimum_height=self.list.setter("height"))
        scroll.add_widget(self.list)
        self.add_widget(scroll)
        self.add_widget(Btn("Закрити", on_release=lambda *_: self.popup.dismiss(),
                            size_hint_y=None, height=dp(44)))
        self.go(self.path)

    def go(self, path):
        path = Path(path)
        try:
            entries = sorted((p for p in path.iterdir() if not p.name.startswith(".")),
                             key=lambda p: (not p.is_dir(), p.name.lower()))
        except PermissionError:
            self.list.clear_widgets()
            self.list.add_widget(label("Немає доступу до цієї папки.", 14, DANGER,
                                       size_hint_y=None, height=dp(30)))
            self.list.add_widget(Btn(
                "Надати доступ до файлів", ACCENT, size_hint_y=None, height=dp(44),
                on_release=lambda *_: App.get_running_app().ask_storage()))
            return
        except OSError as e:
            return App.get_running_app().toast(f"Не вдалося відкрити: {e}")
        self.path = path
        self.path_lb.text = str(path)
        self.list.clear_widgets()
        if IS_ANDROID and not has_all_files():
            # Без «Доступу до всіх файлів» Android 11+ ховає не-медіа файли (.exe тощо)
            self.list.add_widget(label(
                "Android ховає .exe, поки немає доступу до всіх файлів.",
                13, DANGER, size_hint_y=None, height=dp(34)))
            self.list.add_widget(Btn(
                "Надати доступ (потім натисни «Пам'ять»)", ACCENT, size_hint_y=None,
                height=dp(44), on_release=lambda *_: App.get_running_app().ask_storage()))
        if not entries:
            self.list.add_widget(label("Порожньо", 14, MUTED, size_hint_y=None, height=dp(30)))
        for p in entries:
            is_dir = p.is_dir()
            is_exe = p.suffix.lower() in (".exe", ".bat", ".msi", ".lnk")
            b = Btn(("> " if is_dir else "") + p.name,
                    color=SURFACE2 if is_dir else (ACCENT if is_exe else SURFACE),
                    size_hint_y=None, height=dp(44), halign="left", shorten=True,
                    shorten_from="right")
            b.bind(size=lambda w, s: setattr(w, "text_size", (s[0] - dp(20), s[1])))
            b.bind(on_release=lambda _w, p=p, d=is_dir: self.go(p) if d else self.pick(p))
            self.list.add_widget(b)

    def pick(self, p):
        self.on_pick(str(p))
        self.popup.dismiss()


# ---------- застосунок ----------
class PCHubApp(App):
    def on_start(self):
        if IS_ANDROID:
            self.ask_storage()

    def ask_storage(self):
        """Запит доступу до файлів (на Android 11+ це окремий екран налаштувань)."""
        try:
            from android import api_version
            from android.permissions import Permission, request_permissions
            request_permissions([Permission.READ_EXTERNAL_STORAGE,
                                 Permission.WRITE_EXTERNAL_STORAGE])
            if api_version >= 30:
                from jnius import autoclass
                env = autoclass("android.os.Environment")
                if not env.isExternalStorageManager():
                    intent_cls = autoclass("android.content.Intent")
                    settings = autoclass("android.provider.Settings")
                    uri = autoclass("android.net.Uri")
                    act = autoclass("org.kivy.android.PythonActivity").mActivity
                    act.startActivity(intent_cls(
                        settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                        uri.parse("package:" + act.getPackageName())))
        except Exception:  # noqa: BLE001
            self.toast("Відкрий Налаштування телефона > Застосунки > цей застосунок "
                       "(Pydroid 3) > Доступ до всіх файлів і ввімкни")

    title = "PCHub"

    def build(self):
        self.data = Path(self.user_data_dir)
        self.data.mkdir(parents=True, exist_ok=True)
        self.lib_file = self.data / "library.json"
        self.cfg_file = self.data / "settings.json"
        self.games = self._load(self.lib_file, [])
        self.cfg = {"winlator_pkg": "com.winlator", **self._load(self.cfg_file, {})}
        self.query = ""

        root = BoxLayout(orientation="vertical")
        head = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(112),
                         padding=[dp(18), dp(14), dp(18), 0], spacing=dp(8))
        head.add_widget(label("[b]PC[/b][color=7C5CFF]Hub[/color]", 28, markup=True,
                              size_hint_y=None, height=dp(40)))
        self.search = field(hint="Пошук гри...")
        self.search.bind(text=lambda w, t: self._set_query(t))
        head.add_widget(self.search)
        root.add_widget(head)

        self.scroll = ScrollView(bar_width=0)
        self.grid = GridLayout(cols=2, size_hint_y=None, spacing=dp(12), padding=dp(16),
                               row_force_default=True, row_default_height=dp(200))
        self.grid.bind(minimum_height=self.grid.setter("height"))
        self.scroll.add_widget(self.grid)
        root.add_widget(self.scroll)

        nav = Card(color=SURFACE, radius=0, size_hint_y=None, height=dp(64),
                   padding=dp(8), spacing=dp(8))
        nav.add_widget(Btn("Бібліотека", on_release=lambda *_: self.scroll.scroll_to(self.grid)))
        nav.add_widget(Btn("+ Додати гру", color=ACCENT, on_release=lambda *_: self.editor()))
        nav.add_widget(Btn("Налаштування", on_release=lambda *_: self.settings()))
        root.add_widget(nav)

        Window.bind(width=lambda *_: self.refresh())
        self.refresh()
        return root

    # --- дані ---
    @staticmethod
    def _load(path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _save(self):
        self.lib_file.write_text(json.dumps(self.games, ensure_ascii=False, indent=2), "utf-8")
        self.cfg_file.write_text(json.dumps(self.cfg, indent=2), "utf-8")

    def _set_query(self, text):
        self.query = text.strip().lower()
        self.refresh()

    # --- UI ---
    def refresh(self):
        self.grid.clear_widgets()
        self.grid.cols = max(2, int(Window.width / dp(170)))
        shown = [g for g in self.games if self.query in g["name"].lower()]
        if not shown:
            self.grid.add_widget(label("Тут поки порожньо.\nНатисни «+ Додати гру».",
                                       15, MUTED, align="center"))
            return
        for g in shown:
            card = CardBtn(orientation="vertical", padding=dp(8), spacing=dp(6))
            cover = Card(color=cover_color(g["name"]), radius=14)
            cover.add_widget(label(g["name"][:1].upper(), 46, "#FFFFFF", True, "center"))
            card.add_widget(cover)
            card.add_widget(label(g["name"], 15, bold=True, size_hint_y=None, height=dp(22)))
            card.add_widget(label(g["runner"], 12, MUTED, size_hint_y=None, height=dp(16)))
            card.bind(on_release=lambda _w, game=g: self.menu(game))
            self.grid.add_widget(card)

    def toast(self, text):
        box = BoxLayout(padding=dp(14))
        box.add_widget(label(text, 15, align="center"))
        p = popup("", box, 0.25)
        Clock.schedule_once(lambda *_: p.dismiss(), 2.5)

    def menu(self, game):
        box = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(10))
        box.add_widget(label(game["name"], 20, bold=True, size_hint_y=None, height=dp(36)))
        box.add_widget(label(game["exe"], 12, MUTED, size_hint_y=None, height=dp(20)))

        def act(fn):
            def run(*_):
                p.dismiss()
                fn(game)
            return run

        box.add_widget(Btn("Запустити", ACCENT, on_release=act(self.launch)))
        box.add_widget(Btn("Змінити", on_release=act(lambda g: self.editor(g))))
        box.add_widget(Btn("Видалити", DANGER, on_release=act(self.remove)))
        p = popup("", box, 0.55)

    def editor(self, game=None):
        new = game is None
        game = game or {"name": "", "exe": "", "runner": RUNNERS[0], "args": "", "env": ""}
        box = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(10))
        box.add_widget(label("Налаштування гри", 20, bold=True, size_hint_y=None, height=dp(34)))
        name = field(game["name"], "Назва")
        exe = field(game["exe"], "Шлях до .exe")
        args = field(game["args"], "Аргументи")
        env = field(game["env"], "Змінні (A=1 B=2)")
        runner = Spinner(text=game["runner"], values=RUNNERS, size_hint_y=None,
                         height=dp(46), background_normal="", background_color=hx(SURFACE2))
        row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
        row.add_widget(exe)
        row.add_widget(Btn("Огляд", size_hint_x=0.35, on_release=lambda *_: self.browse(exe)))
        for w in (name, row, args, env, runner):
            box.add_widget(w)

        def save(*_):
            if not name.text.strip() or not exe.text.strip():
                return self.toast("Вкажи назву і файл")
            game.update(name=name.text.strip(), exe=exe.text.strip(), args=args.text,
                        env=env.text, runner=runner.text)
            if new:
                self.games.append(game)
            self._save()
            p.dismiss()
            self.refresh()

        box.add_widget(Btn("Зберегти", ACCENT, on_release=save))
        p = popup("", box, 0.8)

    def browse(self, target):
        fb = FileBrowser(lambda path: setattr(target, "text", path))
        fb.popup = popup("", fb, 0.92)

    def remove(self, game):
        self.games.remove(game)
        self._save()
        self.refresh()

    def settings(self):
        box = BoxLayout(orientation="vertical", padding=dp(16), spacing=dp(10))
        box.add_widget(label("Налаштування", 20, bold=True, size_hint_y=None, height=dp(34)))
        box.add_widget(label("Пакет Winlator (або його форка):", 13, MUTED,
                             size_hint_y=None, height=dp(20)))
        pkg = field(self.cfg["winlator_pkg"])
        box.add_widget(pkg)
        box.add_widget(label("Приклад: com.winlator, com.winlator.cmod", 12, MUTED,
                             size_hint_y=None, height=dp(20)))

        def save(*_):
            self.cfg["winlator_pkg"] = pkg.text.strip() or "com.winlator"
            self._save()
            p.dismiss()

        box.add_widget(Widget_spacer())
        box.add_widget(Btn("Зберегти", ACCENT, on_release=save))
        p = popup("", box, 0.5)

    # --- запуск ---
    def launch(self, game):
        try:
            (self._launch_android if IS_ANDROID else self._launch_desktop)(game)
        except Exception as e:  # noqa: BLE001
            self.toast(f"Помилка: {e}")

    def _launch_android(self, game):
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        intent = activity.getPackageManager().getLaunchIntentForPackage(self.cfg["winlator_pkg"])
        if intent is None:
            return self.toast("Winlator не знайдено. Встанови його або змін пакет у налаштуваннях")
        # Шлях до гри копіюємо в буфер - його можна вставити у Winlator.
        # Для форків із підтримкою ярликів можна передати його і як extra.
        Clipboard.copy(game["exe"])
        intent.putExtra("shortcut_path", game["exe"])
        activity.startActivity(intent)
        self.toast("Шлях до гри скопійовано в буфер")

    def _launch_desktop(self, game):
        exe, args = game["exe"], shlex.split(game.get("args", ""))
        env = dict(os.environ)
        for pair in shlex.split(game.get("env", "")):
            if "=" in pair:
                k, v = pair.split("=", 1)
                env[k] = v
        prefix = self.data / "prefixes" / game["name"].replace(" ", "_")
        prefix.mkdir(parents=True, exist_ok=True)
        r = game["runner"]
        if r == "wine":
            if not shutil.which("wine"):
                return self.toast("Wine не встановлено")
            env["WINEPREFIX"] = str(prefix)
            cmd = ["wine", exe, *args]
        elif r == "proton":
            proton = os.environ.get("PROTON_PATH")
            if not proton or not Path(proton).exists():
                return self.toast("Задай змінну PROTON_PATH")
            env["STEAM_COMPAT_DATA_PATH"] = str(prefix)
            env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = str(Path.home() / ".steam")
            cmd = [proton, "run", exe, *args]
        else:
            cmd = [exe, *args]
        subprocess.Popen(cmd, env=env, cwd=str(Path(exe).parent))
        self.toast(f"Запущено: {game['name']}")


def Widget_spacer():
    from kivy.uix.widget import Widget
    return Widget()


if __name__ == "__main__":
    PCHubApp().run()
