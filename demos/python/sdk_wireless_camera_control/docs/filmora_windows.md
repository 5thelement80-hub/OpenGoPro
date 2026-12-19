# GoPro to Wondershare Filmora offload (Windows)

This guide is for Lee's Windows desktop. `gopro-filmora-sync` copies **new** GoPro clips into date-sorted folders that Filmora can import. The tool is **read-only on the camera SD card**: it never deletes, erases, or modifies files on the GoPro.

Hardware verification against a real camera is a separate step from the sandbox unit tests. Use the checklist at the bottom after installing.

## 1. Install

Requirements:

- Windows 10 or 11
- Python 3.11, 3.12, or 3.13 (`python --version`)
- Git
- GoPro with Open GoPro support
- Wondershare Filmora

In **PowerShell**:

```powershell
git clone https://github.com/5thelement80-hub/OpenGoPro.git
cd OpenGoPro\demos\python\sdk_wireless_camera_control
py -3.12 -m pip install --upgrade pip
py -3.12 -m pip install poetry
py -3.12 -m poetry install
py -3.12 -m poetry run gopro-filmora-sync --help
```

If `poetry` is already on `PATH`, the last two commands can be:

```powershell
poetry install
poetry run gopro-filmora-sync --help
```

## 2. Prepare an output folder

Pick a dedicated offload root, for example `D:\FilmoraOffload`. The tool creates:

```text
D:\FilmoraOffload\
  2026-12-19\
    GX010001.MP4
    GX010002.MP4
  clip_manifest.json
  clip_manifest.csv
  filmora_sync_state.json
```

- `YYYY-MM-DD` folders use the clip capture date (UTC).
- `clip_manifest.json` and `clip_manifest.csv` list `filename`, `local_path`, `capture_date`, `file_size`, and `download_status`.
- `filmora_sync_state.json` lets later runs skip clips that are already on disk.

## 3. Dry-run first

A dry-run lists camera media, compares it with local state, and reports what would download vs skip. It does **not** download files.

USB dry-run (PowerShell or CMD):

```powershell
poetry run gopro-filmora-sync --transport usb -i 0711 --output-dir D:\FilmoraOffload --dry-run
```

Wi-Fi dry-run:

```powershell
poetry run gopro-filmora-sync --transport wifi -i 0711 --output-dir D:\FilmoraOffload --dry-run
```

Replace `0711` with the last 4 digits of the GoPro serial number (also the last 4 digits of the default camera SSID).

## 4. USB offload

1. Power on the GoPro.
2. Connect it to the desktop with a data-capable USB cable.
3. If Windows asks, allow the camera / USB network device. Open GoPro talks to the camera over USB HTTP, not as a generic flash drive.
4. Run:

```powershell
poetry run gopro-filmora-sync --transport usb -i 0711 --output-dir D:\FilmoraOffload
```

CMD equivalent:

```cmd
poetry run gopro-filmora-sync --transport usb -i 0711 --output-dir D:\FilmoraOffload
```

## 5. Wi-Fi offload

1. Power on the GoPro and enable wireless connections.
2. Keep the desktop Bluetooth adapter on. The SDK uses BLE to join the camera Wi-Fi access point.
3. Run:

```powershell
poetry run gopro-filmora-sync --transport wifi -i 0711 --output-dir D:\FilmoraOffload
```

Windows may prompt to allow Bluetooth and to join the GoPro Wi-Fi network. Accept those prompts.

## 6. Incremental sync

Run the same command again after shooting more clips. Already-downloaded files are skipped. Only new camera media is copied.

```powershell
poetry run gopro-filmora-sync --transport usb -i 0711 --output-dir D:\FilmoraOffload --dry-run
poetry run gopro-filmora-sync --transport usb -i 0711 --output-dir D:\FilmoraOffload
```

## 7. Import into Filmora

1. Open Wondershare Filmora.
2. Create or open a project.
3. In the Media panel, choose **Import** (or drag files from File Explorer).
4. Browse to `D:\FilmoraOffload\YYYY-MM-DD\`.
5. Select the `.MP4` / photo files for that shoot day and import them.
6. Optionally open `clip_manifest.csv` in Excel to confirm filenames, sizes, and download status before editing.

Filmora does not need the JSON/CSV manifests to edit. They are an audit trail of what was copied.

## 8. Safety notes

- There is no delete option. The camera SD card is left unchanged.
- Keep a dry-run in the habit before the first USB or Wi-Fi copy of the day.
- Detailed SDK logs go to `gopro_demo.log` unless `--log` is set.

## Real-camera hardware checklist

Run these on the Windows desktop with the physical GoPro. Sandbox unit tests do not replace this list.

1. `poetry run gopro-filmora-sync --help` shows `--output-dir`, `--transport`, `-i` / `--identifier`, `--dry-run`, and `--log`, and shows no delete flag.
2. USB dry-run connects, lists clips, and downloads nothing.
3. USB sync writes new clips under `D:\FilmoraOffload\YYYY-MM-DD\` and creates both manifests.
4. A second USB sync skips those clips and does not rewrite them.
5. Confirm on the camera (or Quik / camera playback) that the SD card still contains the original files.
6. Repeat dry-run + sync over Wi-Fi if that transport will be used.
7. Import one date folder into Filmora and confirm the clips play.
