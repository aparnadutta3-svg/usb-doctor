# USB Doctor

USB Doctor is a shared Kivy app for Windows, macOS, Linux, Android, and iOS. On desktop systems it detects USB drives, reports the size the device advertises, checks file systems, offers file-system repair, and can erase/rebuild a drive as one exFAT volume.

## Run on Windows, macOS, or Linux

Install Python 3 and Kivy, then run `python usbdoctor.py` (Windows) or `python3 usbdoctor.py` (macOS/Linux). Install the packages with:

```sh
python -m pip install -r requirements.txt
```

Windows can use `Start_USB_Doctor.bat`; macOS/Linux can use `run_usbdoctor.sh`.

## Build for mobile

- **Android:** Build with Buildozer on Linux (`buildozer android debug`). The app can launch on Android, but Android's storage sandbox does not let an ordinary app run raw disk checks or rewrite a USB drive's partition map. Those actions are disabled in the mobile UI.
- **iOS:** Build with `kivy-ios` and Xcode on macOS. iOS apps can work with user-selected documents on an external drive, but cannot run disk repair or rewrite the drive layout. Those actions are disabled in the mobile UI.

Mobile builds need platform signing and packaging on the corresponding toolchain. This source project does not include signed installer packages.

## Desktop actions

- **Check** runs the operating system's file-system checks.
- **Repair** asks the operating system to repair each volume. Linux volumes must be unmounted. Administrator/root permissions may be required.
- **Erase and rebuild layout** destroys all data on the chosen device and creates one exFAT volume. Confirm by typing the exact device identifier. Administrator/root permissions may be required.

Keep the USB drive connected during operations and back up readable files first. If a drive shows less space than expected, a broken partition layout may hide space and rebuilding can restore it. Software cannot fix a counterfeit or physically failing drive. Verifying actual capacity requires writing and reading the whole device, which may erase data; USB Doctor does not run that test.

## Platform commands

Desktop checks use `diskutil` on macOS, `lsblk`/`fsck` on Linux, and PowerShell/CHKDSK on Windows. Linux layout rebuild also needs `parted`, `partprobe`, and `mkfs.exfat` installed.
