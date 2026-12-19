# filmora_sync.py/Open GoPro, Version 2.0 (C) Copyright 2021 GoPro, Inc. (http://gopro.com/OpenGoPro).

"""Read-only GoPro media offload pipeline for Wondershare Filmora.

This demo lists camera media, downloads only new clips into date-sorted folders,
and writes JSON/CSV manifests. It never deletes or modifies files on the camera
SD card.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from rich.console import Console

from open_gopro import WiredGoPro, WirelessGoPro
from open_gopro.gopro_base import GoProBase
from open_gopro.models import MediaItem
from open_gopro.util import add_cli_args_and_parse
from open_gopro.util.logger import setup_logging

console = Console()

STATE_FILENAME = "filmora_sync_state.json"
JSON_MANIFEST_FILENAME = "clip_manifest.json"
CSV_MANIFEST_FILENAME = "clip_manifest.csv"
MANIFEST_FIELDS = ("filename", "local_path", "capture_date", "file_size", "download_status")
TransportName = Literal["usb", "wifi"]


@dataclass(frozen=True)
class ClipRecord:
    """One clip row written to the Filmora manifests."""

    filename: str
    local_path: str
    capture_date: str
    file_size: int
    download_status: str
    camera_path: str


@dataclass
class SyncResult:
    """Outcome of a Filmora sync run."""

    records: list[ClipRecord]
    downloaded: list[str]
    skipped: list[str]
    would_download: list[str]
    failed: list[str]


def capture_date_from_timestamp(creation_timestamp: str) -> str:
    """Convert a GoPro epoch timestamp into a YYYY-MM-DD folder name.

    Args:
        creation_timestamp (str): Seconds since epoch as reported by the camera.

    Returns:
        str: Capture date formatted as YYYY-MM-DD in UTC.
    """
    return datetime.fromtimestamp(int(creation_timestamp), tz=timezone.utc).strftime("%Y-%m-%d")


def local_clip_path(output_dir: Path, capture_date: str, camera_path: str) -> Path:
    """Build the Filmora-ready destination path for a camera clip.

    Args:
        output_dir (Path): Destination root directory.
        capture_date (str): Capture date formatted as YYYY-MM-DD.
        camera_path (str): Camera path such as ``100GOPRO/GX010001.MP4``.

    Returns:
        Path: Local path under ``<output_dir>/<YYYY-MM-DD>/``.
    """
    return output_dir / capture_date / Path(camera_path).name


def state_file_path(output_dir: Path) -> Path:
    """Return the local incremental-sync state file path.

    Args:
        output_dir (Path): Destination root directory.

    Returns:
        Path: Path to the JSON state file.
    """
    return output_dir / STATE_FILENAME


def load_sync_state(output_dir: Path) -> dict[str, dict[str, Any]]:
    """Load previously downloaded clip records from local state.

    Args:
        output_dir (Path): Destination root directory.

    Returns:
        dict[str, dict[str, Any]]: Mapping of camera path to stored clip metadata.
    """
    path = state_file_path(output_dir)
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    downloaded = payload.get("downloaded", {})
    if not isinstance(downloaded, dict):
        return {}
    return downloaded


def save_sync_state(output_dir: Path, downloaded: dict[str, dict[str, Any]]) -> None:
    """Persist incremental-sync state for later runs.

    Args:
        output_dir (Path): Destination root directory.
        downloaded (dict[str, dict[str, Any]]): Mapping of camera path to stored clip metadata.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"downloaded": downloaded}
    with state_file_path(output_dir).open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def should_skip_clip(camera_path: str, local_path: Path, state: dict[str, dict[str, Any]]) -> bool:
    """Return True when a clip was already downloaded and still exists locally.

    Args:
        camera_path (str): Unique camera media path.
        local_path (Path): Expected local destination path.
        state (dict[str, dict[str, Any]]): Previously downloaded clip records.

    Returns:
        bool: True if the clip should be skipped.
    """
    return camera_path in state and local_path.exists()


def write_manifests(output_dir: Path, records: list[ClipRecord]) -> tuple[Path, Path]:
    """Write JSON and CSV clip manifests with the required Filmora fields.

    Args:
        output_dir (Path): Destination root directory.
        records (list[ClipRecord]): Clip records from the current run.

    Returns:
        tuple[Path, Path]: Paths to the JSON and CSV manifests.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / JSON_MANIFEST_FILENAME
    csv_path = output_dir / CSV_MANIFEST_FILENAME
    serializable = [asdict(record) for record in records]
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump({"clips": serializable}, handle, indent=2)
        handle.write("\n")
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(MANIFEST_FIELDS))
        writer.writeheader()
        for record in records:
            row = asdict(record)
            writer.writerow({field: row[field] for field in MANIFEST_FIELDS})
    return json_path, csv_path


def create_gopro(
    transport: TransportName,
    identifier: str | None = None,
    wifi_interface: str | None = None,
    password: str | None = None,
) -> WiredGoPro | WirelessGoPro:
    """Create a USB or Wi-Fi GoPro client for the selected transport.

    Args:
        transport (TransportName): ``usb`` for WiredGoPro or ``wifi`` for WirelessGoPro.
        identifier (str | None): Last digits of the GoPro serial number.
        wifi_interface (str | None): Optional host Wi-Fi interface name.
        password (str | None): Optional sudo password for Wi-Fi interface control.

    Returns:
        WiredGoPro | WirelessGoPro: A WiredGoPro or WirelessGoPro instance.

    Raises:
        ValueError: If the transport is not ``usb`` or ``wifi``.
    """
    match transport:
        case "usb":
            return WiredGoPro(identifier)
        case "wifi":
            return WirelessGoPro(identifier, host_wifi_interface=wifi_interface, host_sudo_password=password)
        case _:
            raise ValueError(f"Unsupported transport: {transport}")


async def _file_size_for_clip(gopro: Any, camera_path: str, local_path: Path) -> int:
    """Resolve clip size from the local file or camera metadata.

    Args:
        gopro (Any): Connected camera client.
        camera_path (str): Camera media path.
        local_path (Path): Local destination path.

    Returns:
        int: File size in bytes, or 0 if it cannot be determined.
    """
    if local_path.exists():
        return local_path.stat().st_size
    try:
        metadata_response = await gopro.http_command.get_media_metadata(path=camera_path)
        if metadata_response.ok and metadata_response.data is not None:
            return int(metadata_response.data.file_size)
    except Exception:  # pylint: disable = broad-except
        return 0
    return 0


def _report_plan(result: SyncResult, dry_run: bool) -> None:
    """Print a human-readable summary of the sync plan or result.

    Args:
        result (SyncResult): Sync outcome.
        dry_run (bool): Whether this was a dry-run inspection.
    """
    mode = "Dry-run" if dry_run else "Sync"
    console.print(f"{mode} complete: {len(result.records)} clip(s) inspected")
    if dry_run:
        console.print(f"Would download: {len(result.would_download)}")
        for camera_path in result.would_download:
            console.print(f"  + {camera_path}")
    else:
        console.print(f"Downloaded: {len(result.downloaded)}")
        for camera_path in result.downloaded:
            console.print(f"  + {camera_path}")
        if result.failed:
            console.print(f"Failed: {len(result.failed)}")
            for camera_path in result.failed:
                console.print(f"  ! {camera_path}")
    console.print(f"Skipped (already present): {len(result.skipped)}")
    for camera_path in result.skipped:
        console.print(f"  = {camera_path}")


async def sync_media(gopro: Any, output_dir: Path, dry_run: bool = False) -> SyncResult:
    """Offload new camera clips into date-sorted Filmora folders.

    The camera SD card is treated as read-only. This function lists media,
    downloads new files, and writes local manifests. It never deletes or
    modifies files on the camera.

    Args:
        gopro (Any): Connected camera client.
        output_dir (Path): Destination root directory.
        dry_run (bool): If True, inspect and report without downloading files.

    Returns:
        SyncResult: SyncResult describing downloaded, skipped, and failed clips.

    Raises:
        RuntimeError: If the camera media list cannot be retrieved.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    media_response = await gopro.http_command.get_media_list()
    if not media_response.ok or media_response.data is None:
        raise RuntimeError("Failed to retrieve camera media list")

    state = load_sync_state(output_dir)
    records: list[ClipRecord] = []
    downloaded: list[str] = []
    skipped: list[str] = []
    would_download: list[str] = []
    failed: list[str] = []

    media_items: list[MediaItem] = list(media_response.data.files)
    for item in media_items:
        camera_path = item.filename
        capture_date = capture_date_from_timestamp(item.creation_timestamp)
        destination = local_clip_path(output_dir, capture_date, camera_path)
        filename = destination.name

        if should_skip_clip(camera_path, destination, state):
            file_size = await _file_size_for_clip(gopro, camera_path, destination)
            records.append(
                ClipRecord(
                    filename=filename,
                    local_path=str(destination),
                    capture_date=capture_date,
                    file_size=file_size,
                    download_status="skipped",
                    camera_path=camera_path,
                )
            )
            skipped.append(camera_path)
            continue

        if dry_run:
            file_size = await _file_size_for_clip(gopro, camera_path, destination)
            records.append(
                ClipRecord(
                    filename=filename,
                    local_path=str(destination),
                    capture_date=capture_date,
                    file_size=file_size,
                    download_status="would_download",
                    camera_path=camera_path,
                )
            )
            would_download.append(camera_path)
            continue

        destination.parent.mkdir(parents=True, exist_ok=True)
        download_response = await gopro.http_command.download_file(camera_file=camera_path, local_file=destination)
        if download_response.ok and destination.exists():
            file_size = destination.stat().st_size
            records.append(
                ClipRecord(
                    filename=filename,
                    local_path=str(destination),
                    capture_date=capture_date,
                    file_size=file_size,
                    download_status="downloaded",
                    camera_path=camera_path,
                )
            )
            downloaded.append(camera_path)
            state[camera_path] = {
                "filename": filename,
                "local_path": str(destination),
                "capture_date": capture_date,
                "file_size": file_size,
            }
        else:
            records.append(
                ClipRecord(
                    filename=filename,
                    local_path=str(destination),
                    capture_date=capture_date,
                    file_size=0,
                    download_status="failed",
                    camera_path=camera_path,
                )
            )
            failed.append(camera_path)

    if not dry_run:
        save_sync_state(output_dir, state)
    write_manifests(output_dir, records)
    result = SyncResult(
        records=records,
        downloaded=downloaded,
        skipped=skipped,
        would_download=would_download,
        failed=failed,
    )
    _report_plan(result, dry_run=dry_run)
    return result


async def main(args: argparse.Namespace) -> SyncResult | None:
    """Connect to a GoPro and run the Filmora offload workflow.

    Args:
        args (argparse.Namespace): Parsed CLI arguments.

    Returns:
        SyncResult | None: SyncResult when the run completes, otherwise None on connection failure.
    """
    logger = setup_logging(__name__, args.log)
    gopro: GoProBase | None = None
    try:
        async with create_gopro(
            transport=args.transport,
            identifier=args.identifier,
            wifi_interface=getattr(args, "wifi_interface", None),
            password=getattr(args, "password", None),
        ) as gopro:
            return await sync_media(gopro, Path(args.output_dir), dry_run=args.dry_run)
    except Exception as exc:  # pylint: disable = broad-except
        logger.error(repr(exc))
        return None
    finally:
        if gopro:
            await gopro.close()


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the Filmora sync demo.

    Args:
        argv (list[str] | None): Optional argument list. Defaults to process arguments.

    Returns:
        argparse.Namespace: Parsed CLI namespace.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Connect to a GoPro over USB or Wi-Fi and offload new media into "
            "date-sorted folders for Wondershare Filmora. Camera media is never deleted."
        )
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("filmora_offload"),
        help="Destination root directory for date-sorted folders and manifests",
    )
    parser.add_argument(
        "--transport",
        choices=("usb", "wifi"),
        default="wifi",
        help="Camera transport: usb (WiredGoPro) or wifi (WirelessGoPro)",
    )
    parser.add_argument(
        "-i",
        "--identifier",
        type=str,
        default=None,
        help=(
            "Last 4 digits of GoPro serial number, which is the last 4 digits of the default camera SSID. "
            "If not used, first discovered GoPro will be connected to"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect camera media and local state without downloading files",
    )
    if argv is not None:
        # Tests pass an explicit argv; still attach the repo's shared --log / Wi-Fi flags.
        parser.add_argument(
            "--log",
            type=Path,
            help="Location to store detailed log. Defaults to gopro_demo.log",
            default="gopro_demo.log",
        )
        parser.add_argument(
            "--wifi_interface",
            type=str,
            help="System Wifi Interface. If not set, first discovered interface will be used.",
            default=None,
        )
        parser.add_argument(
            "--password",
            action="store_true",
            help="Set to read sudo password from stdin. If not set, you will be prompted for password if needed",
        )
        args = parser.parse_args(argv)
        args.password = None
        return args
    return add_cli_args_and_parse(parser, bluetooth=False, wifi=True)


def entrypoint() -> None:
    """Poetry console-script entrypoint for gopro-filmora-sync."""
    asyncio.run(main(parse_arguments()))


if __name__ == "__main__":
    entrypoint()
