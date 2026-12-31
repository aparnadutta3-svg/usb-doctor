#!/usr/bin/env python3
"""USB Doctor's shared Kivy interface and desktop platform adapters."""

import json
import os
import platform
import subprocess
import threading

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.spinner import Spinner
from kivy.uix.textinput import TextInput
from kivy.utils import platform as KIVY_PLATFORM


SYSTEM = {"macosx": "Darwin", "win": "Windows", "linux": "Linux", "android": "Android", "ios": "iOS"}.get(KIVY_PLATFORM, platform.system())


def run(args, timeout=1800):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    output = (p.stdout + "\n" + p.stderr).strip()
    if p.returncode:
        raise RuntimeError(output or f"Command returned {p.returncode}")
    return output


def powershell(script):
    return run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


def size_text(byte_count):
    return f"{int(byte_count) / 1_000_000_000:.1f} GB ({int(byte_count) / (1024 ** 3):.1f} GiB)"


def list_devices():
    """Return external physical devices. Mobile storage stays inside its OS sandbox."""
    if SYSTEM == "Darwin":
        from plistlib import loads
        result = subprocess.run(["/usr/sbin/diskutil", "list", "-plist", "external", "physical"], capture_output=True, check=True)
        data = loads(result.stdout)
        devices = []
        for d in data.get("AllDisksAndPartitions", []):
            name = d.get("DeviceIdentifier")
            if not name:
                continue
            info = loads(subprocess.run(["/usr/sbin/diskutil", "info", "-plist", f"/dev/{name}"], capture_output=True, check=True).stdout)
            devices.append({"id": name, "name": info.get("MediaName", name), "size": info.get("TotalSize", d.get("Size", 0)), "parts": [p.get("DeviceIdentifier") for p in d.get("Partitions", [])]})
        return devices
    if SYSTEM == "Linux":
        tree = json.loads(run(["lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,TRAN,RM,FSTYPE,MOUNTPOINTS,MODEL"]))
        found = []
        for d in tree.get("blockdevices", []):
            if d.get("type") == "disk" and (d.get("tran") == "usb" or d.get("rm")):
                found.append({"id": "/dev/" + d["name"], "name": (d.get("model") or "USB drive").strip(), "size": d.get("size", 0), "parts": ["/dev/" + p["name"] for p in d.get("children", [])], "tree": d})
        return found
    if SYSTEM == "Windows":
        script = "Get-Disk | Where-Object {$_.BusType -eq 'USB' -and -not $_.IsBoot -and -not $_.IsSystem} | Select-Object Number,FriendlyName,Size,OperationalStatus | ConvertTo-Json -Compress"
        raw = powershell(script)
        data = json.loads(raw) if raw else []
        if isinstance(data, dict):
            data = [data]
        return [{"id": str(d["Number"]), "name": d.get("FriendlyName") or "USB drive", "size": d.get("Size", 0), "parts": [], "status": d.get("OperationalStatus")} for d in data]
    # Android and iOS intentionally do not enumerate raw disks: the OS sandbox does not allow it.
    return []


def check_device(device):
    if SYSTEM == "Darwin":
        lines = [run(["/usr/sbin/diskutil", "verifyDisk", device["id"]])]
        for p in device["parts"]:
            lines.append(run(["/usr/sbin/diskutil", "verifyVolume", p]))
        return "\n\n".join(lines) or "Check finished."
    if SYSTEM == "Linux":
        output = []
        for p in device["parts"]:
            output.append(f"{p}:\n" + run(["fsck", "-n", p]))
        return "\n\n".join(output) if output else "No partitions found on this drive."
    if SYSTEM == "Windows":
        script = f"Get-Partition -DiskNumber {int(device['id'])} | Get-Volume | Where-Object DriveLetter | ForEach-Object {{ chkdsk ($_.DriveLetter + ':') }}"
        return powershell(script) or "No mounted volumes found on this drive."
    raise RuntimeError("USB drive checks are not available on this platform.")


def repair_device(device):
    if SYSTEM == "Darwin":
        if not device["parts"]:
            raise RuntimeError("No volume found. A volume must exist before its file system can be repaired.")
        return "\n\n".join(run(["/usr/sbin/diskutil", "repairVolume", p]) for p in device["parts"])
    if SYSTEM == "Linux":
        tree = device.get("tree", {})
        children = tree.get("children", [])
        mounted = [p.get("name") for p in children if p.get("mountpoints") and any(p.get("mountpoints"))]
        if mounted:
            raise RuntimeError("Unmount the USB volume(s) first, then try again. This avoids repairing a mounted file system.")
        if not device["parts"]:
            raise RuntimeError("No partitions found to repair.")
        return "\n\n".join(run(["fsck", "-y", p]) for p in device["parts"])
    if SYSTEM == "Windows":
        script = f"Get-Partition -DiskNumber {int(device['id'])} | Get-Volume | Where-Object DriveLetter | ForEach-Object {{ chkdsk ($_.DriveLetter + ':') /f }}"
        return powershell(script) or "No mounted volumes found on this drive."
    raise RuntimeError("USB drive repair is not available on this platform.")


def rebuild_device(device):
    """Erase and create one exFAT volume. Caller must obtain confirmation first."""
    if SYSTEM == "Darwin":
        return run(["/usr/sbin/diskutil", "eraseDisk", "ExFAT", "USBDRIVE", "MBRFormat", device["id"]])
    if SYSTEM == "Linux":
        # parted and mkfs.exfat are common Linux tools; elevated privileges are required.
        target = device["id"]
        run(["parted", "-s", target, "mklabel", "msdos", "mkpart", "primary", "1MiB", "100%"])
        subprocess.run(["partprobe", target], capture_output=True, text=True, timeout=60)
        part = target + ("p1" if target[-1:].isdigit() else "1")
        return run(["mkfs.exfat", "-n", "USBDRIVE", part])
    if SYSTEM == "Windows":
        number = int(device["id"])
        script = f"select disk {number}\nclean\nconvert mbr\ncreate partition primary\nformat fs=exfat quick label=USBDRIVE\nassign\nexit\n"
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(script)
            path = f.name
        try:
            return run(["diskpart", "/s", path])
        finally:
            os.unlink(path)
    raise RuntimeError("Rebuilding USB drive layouts is not available on this platform.")


def color(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1,)


class Surface(BoxLayout):
    """A quiet, rounded surface used to group related controls."""

    def __init__(self, fill="#FFFFFF", **kwargs):
        super().__init__(**kwargs)
        self._fill = fill
        with self.canvas.before:
            Color(*color(fill))
            self._shape = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(14)])
        self.bind(pos=self._sync_shape, size=self._sync_shape)

    def _sync_shape(self, *_):
        self._shape.pos = self.pos
        self._shape.size = self.size


def text_label(text, size=14, tone="#17243A", bold=False, italic=False, halign="left"):
    label = Label(
        text=text,
        font_size=sp(size),
        color=color(tone),
        bold=bold,
        italic=italic,
        halign=halign,
        valign="middle",
    )
    label.bind(size=lambda widget, *_: setattr(widget, "text_size", (widget.width, None)))
    return label


def action_button(title, callback, kind="primary"):
    styles = {
        "primary": ("#173B68", "#102D50", "#FFFFFF"),
        "quiet": ("#E8EEF5", "#DCE5EF", "#20354E"),
        "danger": ("#FFF0EE", "#FBE4E0", "#A23931"),
    }
    normal, down, foreground = styles[kind]
    button = Button(
        text=title,
        size_hint_y=None,
        height=dp(46),
        background_normal="",
        background_down="",
        background_color=color(normal),
        color=color(foreground),
        font_size=sp(14),
        bold=True,
    )
    button.bind(on_release=callback)
    button._pressed_color = color(down)
    button.bind(on_press=lambda item: setattr(item, "background_color", item._pressed_color))
    button.bind(on_release=lambda item, *_: setattr(item, "background_color", color(normal)))
    return button


class USBDoctorApp(App):
    title = "USB Doctor | Shreyas Solutions"

    def build(self):
        self.devices = []
        Window.clearcolor = color("#F3F6FA")
        if SYSTEM not in ("Android", "iOS"):
            Window.size = (1080, 820)

        root = BoxLayout(orientation="vertical", spacing=0)
        header = Surface(
            orientation="horizontal",
            size_hint_y=None,
            height=dp(82),
            padding=(dp(28), dp(12), dp(28), dp(12)),
            spacing=dp(14),
            fill="#FFFFFF",
        )

        monogram = Surface(fill="#173B68", orientation="vertical", size_hint=(None, None), size=(dp(48), dp(48)), padding=0)
        monogram.add_widget(text_label("SS", size=16, tone="#FFFFFF", bold=True, halign="center"))
        header.add_widget(monogram)
        brand = BoxLayout(orientation="vertical", spacing=dp(1))
        brand.add_widget(text_label("SHREYAS SOLUTIONS", size=16, tone="#10243E", bold=True, italic=True))
        brand.add_widget(text_label("USB DOCTOR  /  DEVICE CARE", size=9, tone="#718198", bold=True))
        header.add_widget(brand)
        header.add_widget(Label())
        self.status = text_label("●  READY", size=10, tone="#257A69", bold=True, halign="right")
        self.status.size_hint_x = None
        self.status.width = dp(120)
        header.add_widget(self.status)
        root.add_widget(header)

        scroll = ScrollView(do_scroll_x=False, bar_width=dp(5))
        content = BoxLayout(orientation="vertical", padding=(dp(30), dp(24), dp(30), dp(28)), spacing=dp(16), size_hint_y=None)
        content.bind(minimum_height=content.setter("height"))
        scroll.add_widget(content)
        root.add_widget(scroll)

        intro = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(78), spacing=dp(4))
        intro.add_widget(text_label("USB drive diagnostics", size=27, tone="#10243E", bold=True))
        intro.add_widget(text_label("Check drive health, repair file-system issues, and restore a clean layout.", size=13, tone="#627188"))
        content.add_widget(intro)

        drive_card = Surface(orientation="vertical", size_hint_y=None, height=dp(188), padding=(dp(20), dp(16)), spacing=dp(10))
        drive_card.add_widget(text_label("CONNECTED DRIVE", size=10, tone="#718198", bold=True))
        selector_row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(10))
        self.spinner = Spinner(
            text="Choose an external USB drive",
            values=(),
            size_hint=(1, None),
            height=dp(46),
            background_normal="",
            background_color=color("#F2F5F9"),
            color=color("#20354E"),
            font_size=sp(13),
        )
        self.spinner.bind(text=self.select_device)
        selector_row.add_widget(self.spinner)
        self.scan = action_button("Refresh drives", lambda *_: self.refresh(), "quiet")
        self.scan.size_hint_x = None
        self.scan.width = dp(150)
        selector_row.add_widget(self.scan)
        drive_card.add_widget(selector_row)
        self.info = text_label("Connect a USB drive, then choose Refresh drives.", size=12, tone="#627188")
        self.info.size_hint_y = None
        self.info.height = dp(26)
        drive_card.add_widget(self.info)
        content.add_widget(drive_card)

        content.add_widget(text_label("DIAGNOSTICS & REPAIR", size=10, tone="#718198", bold=True, ))
        actions = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(136), spacing=dp(14))
        check_card = Surface(orientation="vertical", padding=(dp(17), dp(14)), spacing=dp(8))
        check_card.add_widget(text_label("Health check", size=16, tone="#142943", bold=True))
        check_card.add_widget(text_label("Run a read-only check of the drive and its file system.", size=12, tone="#67768B"))
        self.check = action_button("Run health check", lambda *_: self.perform("check"), "primary")
        check_card.add_widget(self.check)
        repair_card = Surface(orientation="vertical", padding=(dp(17), dp(14)), spacing=dp(8))
        repair_card.add_widget(text_label("File-system repair", size=16, tone="#142943", bold=True))
        repair_card.add_widget(text_label("Ask the operating system to repair detected file-system issues.", size=12, tone="#67768B"))
        self.repair = action_button("Repair selected drive", lambda *_: self.perform("repair"), "quiet")
        repair_card.add_widget(self.repair)
        actions.add_widget(check_card)
        actions.add_widget(repair_card)
        content.add_widget(actions)

        erase_card = Surface(fill="#FFF9F7", orientation="horizontal", size_hint_y=None, height=dp(108), padding=(dp(18), dp(14)), spacing=dp(16))
        erase_copy = BoxLayout(orientation="vertical", spacing=dp(5))
        erase_copy.add_widget(text_label("Rebuild drive layout", size=15, tone="#552C29", bold=True))
        erase_copy.add_widget(text_label("Creates one exFAT volume. This permanently erases every file on the selected drive.", size=12, tone="#7D5C58"))
        erase_card.add_widget(erase_copy)
        self.erase = action_button("Erase & rebuild", lambda *_: self.confirm_erase(), "danger")
        self.erase.size_hint_x = None
        self.erase.width = dp(168)
        erase_card.add_widget(self.erase)
        content.add_widget(erase_card)

        notice = Surface(fill="#EDF4FA", orientation="horizontal", size_hint_y=None, height=dp(64), padding=(dp(16), dp(10)))
        notice.add_widget(text_label("Capacity note: a suspicious reported size needs a full write/read test. That test can overwrite data; this app does not run it automatically.", size=11, tone="#405A73"))
        content.add_widget(notice)

        log_card = Surface(orientation="vertical", size_hint_y=None, height=dp(190), padding=(dp(18), dp(14)), spacing=dp(8))
        log_card.add_widget(text_label("ACTIVITY", size=10, tone="#718198", bold=True))
        self.log = TextInput(
            text="USB Doctor is ready. Choose a drive to begin.",
            readonly=True,
            multiline=True,
            background_normal="",
            background_active="",
            background_color=color("#F7F9FC"),
            foreground_color=color("#34445A"),
            cursor_color=color("#173B68"),
            font_size=sp(11),
            padding=(dp(10), dp(9)),
        )
        log_card.add_widget(self.log)
        content.add_widget(log_card)

        footer = BoxLayout(size_hint_y=None, height=dp(28))
        footer.add_widget(text_label("SHREYAS SOLUTIONS   •   USB DOCTOR", size=9, tone="#8491A3", bold=True))
        footer.add_widget(text_label(self.platform_short(), size=9, tone="#8491A3", halign="right"))
        content.add_widget(footer)

        self.platform_label = text_label(self.platform_message(), size=11, tone="#405A73")
        self.platform_label.size_hint_y = None
        self.platform_label.height = dp(56)
        if SYSTEM in ("Android", "iOS"):
            notice.orientation = "vertical"
            notice.height = dp(124)
            notice.add_widget(self.platform_label)
            self.scan.disabled = self.check.disabled = self.repair.disabled = self.erase.disabled = True
            self.spinner.disabled = True
        else:
            self.status.text = "●  DESKTOP READY"
        return root

    def platform_short(self):
        return {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux", "Android": "Android", "iOS": "iOS"}.get(SYSTEM, SYSTEM)

    def platform_message(self):
        if SYSTEM == "Android":
            return "Android version: the app runs here, but Android does not allow ordinary apps to scan or repair raw USB disks. Use Files to copy data; desktop repair tools are required for disk checks."
        if SYSTEM == "iOS":
            return "iPhone/iPad version: the app runs here, but iOS only gives apps document-level access to external drives. It cannot repair a disk or rewrite its partition map."
        if SYSTEM == "Windows":
            return "Windows: USB detection and file-system checks use PowerShell and CHKDSK. Repair and erase may ask for administrator access."
        if SYSTEM == "Linux":
            return "Linux: USB detection uses lsblk. Repair and erase need system permissions; file systems must be unmounted for repair."
        if SYSTEM == "Darwin":
            return "macOS: USB detection and repair use the built-in diskutil utility. macOS may ask for administrator access."
        return f"Platform {SYSTEM} is not supported for drive operations."

    def selected(self):
        try:
            return self.devices[int(self.spinner.text.split(" | ")[0])]
        except (ValueError, IndexError):
            return None

    def refresh(self):
        try:
            self.status.text = "●  SCANNING"
            self.devices = list_devices()
            labels = [f"{i} | {d['name']} | {size_text(d['size'])}" for i, d in enumerate(self.devices)]
            self.spinner.values = labels
            if labels:
                self.spinner.text = labels[0]
                self.log.text = f"Found {len(labels)} external drive(s).\n"
                self.status.text = f"●  {len(labels)} DRIVE(S) FOUND"
                self.select_device(self.spinner, labels[0])
            else:
                self.spinner.text = "No external USB drive found"
                self.info.text = "Connect a drive and press Find drives."
                self.log.text = "No external physical drives found."
                self.status.text = "●  NO DRIVE FOUND"
        except Exception as e:
            self.log.text = f"Could not scan drives:\n{e}"
            self.status.text = "●  CHECK CONNECTION"

    def select_device(self, _spinner, _text):
        d = self.selected()
        if d:
            self.info.text = f"Device: {d['id']}    Reported size: {size_text(d['size'])}"

    def perform(self, action):
        d = self.selected()
        if not d:
            self.log.text = "Choose an external drive first."
            return
        self.log.text = f"Running {action} on {d['id']}… Keep the drive connected.\n"
        self.status.text = f"●  {action.upper()} IN PROGRESS"
        def worker():
            try:
                output = check_device(d) if action == "check" else repair_device(d)
                result = f"{action.title()} finished.\n\n{output}"
            except Exception as e:
                result = f"Operation stopped:\n{e}\n\nCheck permissions and make sure the drive remains connected."
            Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
            Clock.schedule_once(lambda *_: setattr(self.status, "text", "●  OPERATION COMPLETE" if "finished." in result else "●  ACTION NEEDED"))
        threading.Thread(target=worker, daemon=True).start()

    def confirm_erase(self):
        d = self.selected()
        if not d:
            self.log.text = "Choose an external drive first."
            return
        # Multi-step confirmation keeps destructive action deliberate across all platforms.
        from kivy.uix.popup import Popup
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.label import Label
        from kivy.uix.button import Button
        box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(8))
        box.add_widget(Label(text=f"This erases every file on {d['id']} ({size_text(d['size'])}) and creates one exFAT volume. Back up files first.", halign="center"))
        field = TextInput(hint_text=f"Type {d['id']} to confirm", multiline=False, size_hint_y=None, height=dp(42))
        box.add_widget(field)
        buttons = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        popup = Popup(title="Erase USB drive?", content=box, size_hint=(0.85, 0.42), auto_dismiss=True)
        cancel = Button(text="Cancel"); go = Button(text="Erase drive", background_color=(0.75, 0.2, 0.2, 1))
        buttons.add_widget(cancel); buttons.add_widget(go); box.add_widget(buttons)
        cancel.bind(on_release=popup.dismiss)
        def erase(*_):
            if field.text != d["id"]:
                self.log.text = "Canceled: device identifier did not match."
                popup.dismiss()
                return
            popup.dismiss()
            self.log.text = f"Erasing {d['id']}… Keep it connected.\n"
            self.status.text = "●  REBUILD IN PROGRESS"
            def worker():
                try: result = rebuild_device(d)
                except Exception as e: result = f"Operation stopped:\n{e}"
                Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
                Clock.schedule_once(lambda *_: setattr(self.status, "text", "●  DRIVE REBUILT" if "Operation stopped" not in result else "●  ACTION NEEDED"))
            threading.Thread(target=worker, daemon=True).start()
        go.bind(on_release=erase)
        popup.open()


if __name__ == "__main__":
    USBDoctorApp().run()
