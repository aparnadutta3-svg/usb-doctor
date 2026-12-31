#!/usr/bin/env python3
"""USB Doctor's shared Kivy interface and desktop platform adapters."""

import json
import os
import platform
import subprocess
import threading

from kivy.app import App
from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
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


class USBDoctorApp(App):
    title = "USB Doctor"

    def build(self):
        self.devices = []
        root = BoxLayout(orientation="vertical", padding=dp(20), spacing=dp(10))
        root.add_widget(Label(text="USB Doctor", font_size="26sp", bold=True, size_hint_y=None, height=dp(42), halign="left", text_size=(None, None)))
        root.add_widget(Label(text="Simple checks and repair for USB flash drives", size_hint_y=None, height=dp(28)))
        self.platform_label = Label(text=self.platform_message(), size_hint_y=None, height=dp(72), halign="left", valign="middle")
        self.platform_label.bind(size=lambda w, *_: setattr(w, "text_size", (w.width, None)))
        root.add_widget(self.platform_label)
        self.spinner = Spinner(text="Choose an external USB drive", values=(), size_hint_y=None, height=dp(48))
        self.spinner.bind(text=self.select_device)
        root.add_widget(self.spinner)
        self.info = Label(text="Drive details appear here after scanning.", size_hint_y=None, height=dp(52), halign="left", valign="middle")
        self.info.bind(size=lambda w, *_: setattr(w, "text_size", (w.width, None)))
        root.add_widget(self.info)
        actions = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
        self.scan = Button(text="Find drives", on_release=lambda *_: self.refresh())
        self.check = Button(text="Check", on_release=lambda *_: self.perform("check"))
        self.repair = Button(text="Repair", on_release=lambda *_: self.perform("repair"))
        actions.add_widget(self.scan); actions.add_widget(self.check); actions.add_widget(self.repair)
        root.add_widget(actions)
        self.erase = Button(text="Erase and rebuild layout", size_hint_y=None, height=dp(48), on_release=lambda *_: self.confirm_erase())
        root.add_widget(self.erase)
        root.add_widget(Label(text="Capacity warning: a full test of whether a drive really holds its advertised size must write across it and can erase data. A counterfeit drive cannot be fixed by software.", size_hint_y=None, height=dp(74), halign="left", valign="middle"))
        self.log = TextInput(text="Ready. Connect a USB drive and choose Find drives.", readonly=True, multiline=True)
        root.add_widget(self.log)
        if SYSTEM in ("Android", "iOS"):
            self.scan.disabled = self.check.disabled = self.repair.disabled = self.erase.disabled = True
            self.spinner.disabled = True
        return root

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
            self.devices = list_devices()
            labels = [f"{i} | {d['name']} | {size_text(d['size'])}" for i, d in enumerate(self.devices)]
            self.spinner.values = labels
            if labels:
                self.spinner.text = labels[0]
                self.log.text = f"Found {len(labels)} external drive(s).\n"
                self.select_device(self.spinner, labels[0])
            else:
                self.spinner.text = "No external USB drive found"
                self.info.text = "Connect a drive and press Find drives."
                self.log.text = "No external physical drives found."
        except Exception as e:
            self.log.text = f"Could not scan drives:\n{e}"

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
        def worker():
            try:
                output = check_device(d) if action == "check" else repair_device(d)
                result = f"{action.title()} finished.\n\n{output}"
            except Exception as e:
                result = f"Operation stopped:\n{e}\n\nCheck permissions and make sure the drive remains connected."
            Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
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
            def worker():
                try: result = rebuild_device(d)
                except Exception as e: result = f"Operation stopped:\n{e}"
                Clock.schedule_once(lambda *_: setattr(self.log, "text", result))
            threading.Thread(target=worker, daemon=True).start()
        go.bind(on_release=erase)
        popup.open()


if __name__ == "__main__":
    USBDoctorApp().run()
