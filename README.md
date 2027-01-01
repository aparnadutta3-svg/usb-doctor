# Shreyas Solutions USB Doctor

USB Doctor is a Shreyas Solutions app for Windows, macOS, Linux, Android, and iOS. It opens with the supplied Shreyas Industries logo and a short loading screen, then shows a restrained macOS-inspired drive utility interface. Alongside operating-system file-system repair, USB Doctor adds a write/read capacity test to check whether the drive can store the space it reports.

## Run on Windows, macOS, or Linux

Install Python 3 and Kivy. Open Terminal in the unzipped project folder. If Terminal opens somewhere else, type `cd `, drag the project folder into the Terminal window, and press Return. Then run:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python usbdoctor.py
```

On Windows, install Python 3 and Kivy with `python -m pip install -r requirements.txt`, then open `Start_USB_Doctor.bat`.

## Build for mobile

- **Android:** Build with Buildozer on Linux (`buildozer android debug`). The app can launch on Android, but Android's storage sandbox does not let an ordinary app run raw disk checks or rewrite a USB drive's partition map. Those actions are disabled in the mobile UI.
- **iOS:** Build with `kivy-ios` and Xcode on macOS. iOS apps can work with user-selected documents on an external drive, but cannot run disk repair or rewrite the drive layout. Those actions are disabled in the mobile UI.

Mobile builds need platform signing and packaging on the corresponding toolchain. This source project does not include signed installer packages.

## Desktop actions

- **Check** runs the operating system's file-system checks.
- **Repair** asks the operating system to repair each volume. Linux volumes must be unmounted. Administrator/root permissions may be required.
- **Test real capacity** lets you compare the reported size with the size printed on the drive, then writes and reads back nearly all free space on the selected mounted volume and removes temporary test data. It runs only when the volume has less than 128 MiB in use. The test can take a long time; counterfeit drives may overwrite existing data when they run past their real capacity, so back up files first.
- **Erase and rebuild layout** destroys all data on the chosen device and creates one exFAT volume. Confirm by typing the exact device identifier. Administrator/root permissions may be required.

Keep the USB drive connected during operations and back up readable files first. If a drive shows less space than expected, a broken partition layout may hide space and rebuilding can restore it. Software cannot fix a counterfeit or physically failing drive. A passing capacity test confirms the tested free space could be written and read back at that time; it is not a guarantee against future failure.

## Platform commands

Desktop checks use `diskutil` on macOS, `lsblk`/`fsck` on Linux, and PowerShell/CHKDSK on Windows. Linux layout rebuild also needs `parted`, `partprobe`, and `mkfs.exfat` installed.

## License

USB Doctor is available under the MIT License. See [LICENSE](LICENSE).
