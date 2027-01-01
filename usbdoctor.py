#!/usr/bin/env python3
"""USB Doctor's shared Kivy interface and desktop platform adapters."""

import json
import hashlib
import os
import platform
import shutil
import subprocess
import tempfile
import threading

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, Rectangle, RoundedRectangle
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.progressbar import ProgressBar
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
            parts = [p.get("DeviceIdentifier") for p in d.get("Partitions", []) if p.get("DeviceIdentifier")]
            mounts = []
            for part in parts:
                pinfo = loads(subprocess.run(["/usr/sbin/diskutil", "info", "-plist", f"/dev/{part}"], capture_output=True, check=True).stdout)
                if pinfo.get("MountPoint"):
                    mounts.append(pinfo["MountPoint"])
            devices.append({"id": name, "name": info.get("MediaName", name), "size": info.get("TotalSize", d.get("Size", 0)), "parts": parts, "mounts": mounts})
        return devices
    if SYSTEM == "Linux":
        tree = json.loads(run(["lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,TRAN,RM,FSTYPE,MOUNTPOINTS,MODEL"]))
        found = []
        for d in tree.get("blockdevices", []):
            if d.get("type") == "disk" and (d.get("tran") == "usb" or d.get("rm")):
                parts = d.get("children", [])
                mounts = [point for part in parts for point in (part.get("mountpoints") or []) if point]
                found.append({"id": "/dev/" + d["name"], "name": (d.get("model") or "USB drive").strip(), "size": d.get("size", 0), "parts": ["/dev/" + p["name"] for p in parts], "mounts": mounts, "tree": d})
        return found
    if SYSTEM == "Windows":
        script = "Get-Disk | Where-Object {$_.BusType -eq 'USB' -and -not $_.IsBoot -and -not $_.IsSystem} | ForEach-Object { $volumes = @(Get-Partition -DiskNumber $_.Number | Get-Volume | Where-Object DriveLetter | ForEach-Object { [PSCustomObject]@{MountPoint=($_.DriveLetter + ':\\')} }); [PSCustomObject]@{Number=$_.Number; FriendlyName=$_.FriendlyName; Size=$_.Size; OperationalStatus=$_.OperationalStatus; Volumes=$volumes} } | ConvertTo-Json -Compress"
        raw = powershell(script)
        data = json.loads(raw) if raw else []
        if isinstance(data, dict):
            data = [data]
        devices = []
        for d in data:
            volumes = d.get("Volumes") or []
            if isinstance(volumes, dict):
                volumes = [volumes]
            devices.append({"id": str(d["Number"]), "name": d.get("FriendlyName") or "USB drive", "size": d.get("Size", 0), "parts": [], "mounts": [v.get("MountPoint") for v in volumes if v.get("MountPoint")], "status": d.get("OperationalStatus")})
        return devices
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


def test_real_capacity(device, expected_bytes=None, progress=None):
    """Write and read back nearly all free space on a mostly empty mounted volume."""
    mounts = device.get("mounts") or []
    if not mounts:
        raise RuntimeError("Mount the USB volume first. A capacity test needs a writable volume.")
    mount = mounts[0]
    usage = shutil.disk_usage(mount)
    safety_limit = 128 * 1024 * 1024
    if usage.used > safety_limit:
        raise RuntimeError(
            f"Safety stop: this volume already uses {size_text(usage.used)}. Back up your files and test an empty drive; a counterfeit controller can overwrite existing data."
        )
    reserve = max(safety_limit, int(usage.total * 0.01))
    total = max(0, usage.free - reserve)
    if total < 64 * 1024 * 1024:
        raise RuntimeError("Not enough free space for a meaningful capacity test.")

    if progress:
        progress(f"Writing {size_text(total)} of test data to {mount}…")
    test_dir = tempfile.mkdtemp(prefix=".usbdoctor-capacity-", dir=mount)
    segment_size = 1024 * 1024 * 1024  # Stay below FAT32's per-file size limit.
    block_size = 4 * 1024 * 1024
    seed = os.urandom(32)
    written_hashes = []
    paths = []
    try:
        remaining = total
        index = 0
        while remaining:
            path = os.path.join(test_dir, f"probe-{index:03d}.bin")
            segment = min(segment_size, remaining)
            digest = hashlib.sha256()
            with open(path, "wb") as target:
                offset = 0
                while offset < segment:
                    token = hashlib.sha256(seed + index.to_bytes(4, "big") + offset.to_bytes(8, "big")).digest()
                    block = (token * ((block_size + len(token) - 1) // len(token)))[:block_size]
                    chunk = block[:min(block_size, segment - offset)]
                    target.write(chunk)
                    digest.update(chunk)
                    offset += len(chunk)
                target.flush()
                os.fsync(target.fileno())
            paths.append(path)
            written_hashes.append(digest.digest())
            remaining -= segment
            index += 1
            if progress:
                progress(f"Wrote {size_text(total - remaining)} of {size_text(total)}…")

        for index, (path, expected) in enumerate(zip(paths, written_hashes)):
            digest = hashlib.sha256()
            with open(path, "rb") as source:
                while True:
                    chunk = source.read(block_size)
                    if not chunk:
                        break
                    digest.update(chunk)
            if digest.digest() != expected:
                raise RuntimeError("Read-back data did not match. The drive may be counterfeit or failing; stop using it for important files.")
            if progress:
                progress(f"Verified segment {index + 1} of {len(paths)}…")
        result = f"Capacity test passed. Wrote and read back {size_text(total)} successfully. Temporary test data was removed."
        if expected_bytes:
            difference = (device["size"] - expected_bytes) / expected_bytes
            if difference > 0.12:
                result += f"\nReported capacity is more than 12% above the label size ({size_text(expected_bytes)}). The write/read test passed for the reported free space, but this mismatch deserves caution."
            elif difference < -0.12:
                result += f"\nReported capacity is more than 12% below the label size ({size_text(expected_bytes)}). The drive may have a partition or controller issue."
            else:
                result += f"\nReported capacity is close to the label size ({size_text(expected_bytes)})."
        return result
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)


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


def paint_background(widget, fill):
    with widget.canvas.before:
        Color(*color(fill))
        shape = Rectangle(pos=widget.pos, size=widget.size)
    widget.bind(pos=lambda instance, *_: setattr(shape, "pos", instance.pos))
    widget.bind(size=lambda instance, *_: setattr(shape, "size", instance.size))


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
        "primary": ("#007AFF", "#0065D1", "#FFFFFF"),
        "quiet": ("#E9E9EB", "#D9D9DC", "#1D1D1F"),
        "danger": ("#FFF3F2", "#FBE5E2", "#B42318"),
    }
    normal, down, foreground = styles[kind]
    button = Button(
        text=title,
        size_hint_y=None,
        height=dp(32),
        background_normal="",
        background_down="",
        background_color=color(normal),
        color=color(foreground),
        font_size=sp(13),
        bold=False,
    )
    button.bind(on_release=callback)
    button._pressed_color = color(down)
    button.bind(on_press=lambda item: setattr(item, "background_color", item._pressed_color))
    button.bind(on_release=lambda item, *_: setattr(item, "background_color", color(normal)))
    return button


class USBDoctorApp(App):
    title = "Shreyas Industries | USB Doctor"

    def build(self):
        self.devices = []
        Window.clearcolor = color("#F5F5F7")
        if SYSTEM not in ("Android", "iOS"):
            Window.size = (960, 680)

        splash = BoxLayout(orientation="vertical", padding=dp(24))
        paint_background(splash, "#FFFFFF")
        center = BoxLayout(orientation="vertical", spacing=dp(12), size_hint=(1, None), height=dp(210), padding=(dp(50), 0))
        center.add_widget(Label())
        logo = Image(
            source=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "shreyas-industries-logo.jpg"),
            size_hint=(1, None),
            height=dp(68),
            allow_stretch=True,
            keep_ratio=True,
        )
        center.add_widget(logo)
        center.add_widget(text_label("USB Doctor", size=24, tone="#1D1D1F", bold=True, halign="center"))
        center.add_widget(text_label("Preparing your drive utility…", size=13, tone="#6E6E73", halign="center"))
        self.splash_progress = ProgressBar(max=100, value=4, size_hint_y=None, height=dp(4))
        center.add_widget(self.splash_progress)
        center.add_widget(Label())
        anchor = BoxLayout(orientation="vertical")
        anchor.add_widget(Label())
        anchor.add_widget(center)
        anchor.add_widget(Label())
        splash.add_widget(anchor)
        splash.add_widget(text_label("SHREYAS INDUSTRIES  •  USB DRIVE CARE", size=9, tone="#8E8E93", bold=True, halign="center"))
        self._splash_task = Clock.schedule_interval(self._advance_splash, 0.12)
        Clock.schedule_once(self._finish_splash, 1.8)
        return splash

    def _advance_splash(self, _dt):
        if self.splash_progress.value < 94:
            self.splash_progress.value += 6

    def _finish_splash(self, _dt):
        if self._splash_task:
            self._splash_task.cancel()
        self.root.clear_widgets()
        self.root.add_widget(self.build_main())

    def build_main(self):
        mobile = SYSTEM in ("Android", "iOS")
        root = BoxLayout(orientation="vertical", spacing=0)
        paint_background(root, "#F5F5F7")

        toolbar = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(64), padding=(dp(16), dp(7)), spacing=dp(15))
        paint_background(toolbar, "#FFFFFF")
        logo = Image(
            source=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "shreyas-industries-logo.jpg"),
            size_hint=(None, None),
            size=(dp(236), dp(48)),
            allow_stretch=True,
            keep_ratio=True,
        )
        toolbar.add_widget(logo)
        toolbar.add_widget(text_label("USB Doctor", size=17, tone="#1D1D1F", bold=True))
        toolbar.add_widget(Label())
        self.status = text_label("Ready", size=11, tone="#6E6E73", halign="right")
        self.status.size_hint_x = None
        self.status.width = dp(130)
        toolbar.add_widget(self.status)
        root.add_widget(toolbar)

        body = BoxLayout(orientation="vertical" if mobile else "horizontal", spacing=0)
        sidebar = Surface(
            fill="#F0F0F2",
            orientation="vertical",
            padding=(dp(15), dp(16)),
            spacing=dp(9),
            size_hint=(1, None) if mobile else (None, 1),
            height=dp(142) if mobile else 0,
            width=0 if mobile else dp(232),
        )
        side_heading = text_label("External Drives", size=13, tone="#4B4B50", bold=True)
        side_heading.size_hint_y = None
        side_heading.height = dp(24)
        sidebar.add_widget(side_heading)
        self.spinner = Spinner(
            text="Choose a USB drive",
            values=(),
            size_hint=(1, None),
            height=dp(34),
            background_normal="",
            background_color=color("#FFFFFF"),
            color=color("#1D1D1F"),
            font_size=sp(12),
        )
        self.spinner.bind(text=self.select_device)
        sidebar.add_widget(self.spinner)
        self.scan = action_button("Refresh", lambda *_: self.refresh(), "quiet")
        self.scan.size_hint_y = None
        self.scan.height = dp(32)
        sidebar.add_widget(self.scan)
        self.sidebar_note = text_label("Connect a drive, then refresh the list.", size=10, tone="#6E6E73")
        self.sidebar_note.size_hint_y = None
        self.sidebar_note.height = dp(36)
        sidebar.add_widget(self.sidebar_note)
        if mobile:
            sidebar.height = dp(150)
        else:
            sidebar.add_widget(Label())
            sidebar.add_widget(text_label(self.platform_short(), size=10, tone="#8E8E93"))
        body.add_widget(sidebar)

        detail_scroll = ScrollView(do_scroll_x=False, bar_width=dp(4))
        content = BoxLayout(orientation="vertical", padding=(dp(25), dp(22), dp(25), dp(22)), spacing=dp(13), size_hint_y=None)
        content.bind(minimum_height=content.setter("height"))
        detail_scroll.add_widget(content)
        body.add_widget(detail_scroll)
        root.add_widget(body)

        heading = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(68), spacing=dp(1))
        heading.add_widget(text_label("Drive details", size=23, tone="#1D1D1F", bold=True))
        heading.add_widget(text_label("First Aid and file-system tools", size=12, tone="#6E6E73"))
        content.add_widget(heading)

        overview = Surface(orientation="vertical", size_hint_y=None, height=dp(151), padding=(dp(16), dp(11)), spacing=dp(4))
        overview.add_widget(text_label("Selected device", size=11, tone="#6E6E73"))
        self.drive_title = text_label("No USB drive selected", size=17, tone="#1D1D1F", bold=True)
        overview.add_widget(self.drive_title)
        self.info = text_label("Choose a device from the sidebar.", size=11, tone="#6E6E73")
        overview.add_widget(self.info)
        expected_row = BoxLayout(size_hint_y=None, height=dp(32), spacing=dp(8))
        expected_label = text_label("Capacity on label", size=11, tone="#6E6E73")
        expected_label.size_hint_x = None
        expected_label.width = dp(116)
        expected_row.add_widget(expected_label)
        self.expected = Spinner(
            text="Not specified",
            values=("Not specified", "4 GB", "8 GB", "16 GB", "32 GB", "64 GB", "128 GB", "256 GB"),
            size_hint=(None, None),
            width=dp(150),
            height=dp(30),
            background_normal="",
            background_color=color("#F0F0F2"),
            color=color("#1D1D1F"),
            font_size=sp(11),
        )
        self.expected.bind(text=lambda *_: self.update_capacity_estimate())
        expected_row.add_widget(self.expected)
        overview.add_widget(expected_row)
        content.add_widget(overview)

        health = Surface(orientation="vertical", size_hint_y=None, height=dp(154), padding=(dp(16), dp(13)), spacing=dp(8))
        health.add_widget(text_label("First Aid", size=16, tone="#1D1D1F", bold=True))
        health.add_widget(text_label("Check and repair file-system issues, or verify that the drive can really store its reported capacity.", size=12, tone="#6E6E73"))
        health_buttons = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(8))
        self.check = action_button("Check drive", lambda *_: self.perform("check"), "primary")
        self.repair = action_button("Repair file system", lambda *_: self.perform("repair"), "quiet")
        self.capacity = action_button("Test real capacity…", lambda *_: self.confirm_capacity_test(), "quiet")
        health_buttons.add_widget(self.check)
        health_buttons.add_widget(self.repair)
        health_buttons.add_widget(self.capacity)
        health.add_widget(health_buttons)
        content.add_widget(health)

        erase_card = Surface(fill="#FFFFFF", orientation="vertical", size_hint_y=None, height=dp(114), padding=(dp(16), dp(12)), spacing=dp(7))
        erase_card.add_widget(text_label("Erase and rebuild", size=15, tone="#1D1D1F", bold=True))
        erase_card.add_widget(text_label("Creates one exFAT volume and deletes all files on the selected drive.", size=11, tone="#6E6E73"))
        self.erase = action_button("Erase drive…", lambda *_: self.confirm_erase(), "danger")
        self.erase.size_hint_x = None
        self.erase.width = dp(132)
        erase_card.add_widget(self.erase)
        content.add_widget(erase_card)

        if mobile:
            note = Surface(fill="#FFF8E7", orientation="vertical", size_hint_y=None, height=dp(120), padding=(dp(14), dp(10)), spacing=dp(6))
            note.add_widget(text_label("Mobile storage access", size=12, tone="#59451A", bold=True))
            note.add_widget(text_label(self.platform_message(), size=11, tone="#6E5B2F"))
            content.add_widget(note)

        activity = Surface(orientation="vertical", size_hint_y=None, height=dp(156), padding=(dp(14), dp(10)), spacing=dp(6))
        activity.add_widget(text_label("Activity", size=12, tone="#1D1D1F", bold=True))
        self.log = TextInput(
            text="USB Doctor is ready.",
            readonly=True,
            multiline=True,
            background_normal="",
            background_active="",
            background_color=color("#F7F7F8"),
            foreground_color=color("#3A3A3C"),
            cursor_color=color("#007AFF"),
            font_size=sp(11),
            padding=(dp(9), dp(8)),
        )
        activity.add_widget(self.log)
        content.add_widget(activity)
        content.add_widget(text_label("Capacity verification requires a full write/read test and may overwrite data.", size=10, tone="#8E8E93"))

        if mobile:
            self.scan.disabled = self.check.disabled = self.repair.disabled = self.capacity.disabled = self.erase.disabled = True
            self.spinner.disabled = True
            self.expected.disabled = True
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
            self.status.text = "Scanning drives"
            self.devices = list_devices()
            labels = [f"{i} | {d['name']} | {size_text(d['size'])}" for i, d in enumerate(self.devices)]
            self.spinner.values = labels
            if labels:
                self.spinner.text = labels[0]
                self.log.text = f"Found {len(labels)} external drive(s).\n"
                self.status.text = f"{len(labels)} drive(s) found"
                self.select_device(self.spinner, labels[0])
            else:
                self.spinner.text = "No external USB drive found"
                self.info.text = "Connect a drive and choose Refresh."
                self.drive_title.text = "No USB drive selected"
                self.sidebar_note.text = "Connect a drive, then refresh the list."
                self.log.text = "No external physical drives found."
                self.status.text = "No drive found"
        except Exception as e:
            self.log.text = f"Could not scan drives:\n{e}"
            self.status.text = "Check connection"

    def select_device(self, _spinner, _text):
        d = self.selected()
        if d:
            self.drive_title.text = d["name"]
            self.sidebar_note.text = f"Selected · {size_text(d['size'])}"
            self.update_capacity_estimate()

    def expected_capacity_bytes(self):
        value = self.expected.text
        if value == "Not specified":
            return None
        try:
            return int(value.split()[0]) * 1_000_000_000
        except (ValueError, IndexError):
            return None

    def update_capacity_estimate(self):
        d = self.selected()
        if not d:
            return
        expected = self.expected_capacity_bytes()
        summary = f"Device {d['id']}    •    Reports {size_text(d['size'])}"
        if expected:
            difference = (d["size"] - expected) / expected
            if difference > 0.12:
                summary += f"    •    Above {size_text(expected)} label"
            elif difference < -0.12:
                summary += f"    •    Below {size_text(expected)} label"
            else:
                summary += "    •    Close to label size"
        self.info.text = summary

    def perform(self, action):
        d = self.selected()
        if not d:
            self.log.text = "Choose an external drive first."
            return
        expected_capacity = self.expected_capacity_bytes() if action == "capacity" else None
        self.log.text = f"Running {action} on {d['id']}… Keep the drive connected.\n"
        self.status.text = f"{action.title()} in progress"
        def worker():
            try:
                if action == "check":
                    output = check_device(d)
                elif action == "repair":
                    output = repair_device(d)
                else:
                    def report(message):
                        Clock.schedule_once(lambda *_: setattr(self.log, "text", message))
                        Clock.schedule_once(lambda *_: setattr(self.status, "text", "Testing capacity"))
                    output = test_real_capacity(d, expected_capacity, report)
                result = f"{action.title()} finished.\n\n{output}"
            except Exception as e:
                result = f"Operation stopped:\n{e}\n\nCheck permissions and make sure the drive remains connected."
            Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
            Clock.schedule_once(lambda *_: setattr(self.status, "text", "Operation complete" if "finished." in result else "Action needed"))
        threading.Thread(target=worker, daemon=True).start()

    def confirm_capacity_test(self):
        d = self.selected()
        if not d:
            self.log.text = "Choose an external drive first."
            return
        from kivy.uix.popup import Popup
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.label import Label
        from kivy.uix.button import Button
        box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(9))
        expected = self.expected_capacity_bytes()
        label_note = f" The drive label says {size_text(expected)}." if expected else ""
        box.add_widget(Label(
            text=f"This writes and reads almost all free space on {d['id']} ({size_text(d['size'])}).{label_note} It can take a long time. On a counterfeit drive, the test may damage existing files. Back up the drive first.",
            halign="left",
            valign="middle",
        ))
        field = TextInput(hint_text=f"Type {d['id']} to confirm", multiline=False, size_hint_y=None, height=dp(38))
        box.add_widget(field)
        buttons = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(8))
        popup = Popup(title="Run full capacity test?", content=box, size_hint=(0.9, 0.46), auto_dismiss=True)
        cancel = Button(text="Cancel")
        go = Button(text="Test capacity", background_normal="", background_color=color("#007AFF"), color=color("#FFFFFF"))
        buttons.add_widget(cancel)
        buttons.add_widget(go)
        box.add_widget(buttons)
        cancel.bind(on_release=popup.dismiss)
        def start_test(*_):
            if field.text != d["id"]:
                self.log.text = "Canceled: device identifier did not match."
                popup.dismiss()
                return
            popup.dismiss()
            self.perform("capacity")
        go.bind(on_release=start_test)
        popup.open()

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
            self.status.text = "Rebuilding drive"
            def worker():
                try: result = rebuild_device(d)
                except Exception as e: result = f"Operation stopped:\n{e}"
                Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
                Clock.schedule_once(lambda *_: setattr(self.status, "text", "Drive rebuilt" if "Operation stopped" not in result else "Action needed"))
            threading.Thread(target=worker, daemon=True).start()
        go.bind(on_release=erase)
        popup.open()


if __name__ == "__main__":
    USBDoctorApp().run()
