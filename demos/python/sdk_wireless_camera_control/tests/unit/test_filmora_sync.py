"""Unit tests for the GoPro-to-Filmora read-only media offload pipeline."""

from __future__ import annotations

import csv
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from open_gopro.demos import filmora_sync
from open_gopro.models import GoProResp, MediaList
from open_gopro.models.constants import ErrorCode

MEDIA_LIST_PAYLOAD: dict[str, Any] = {
    "id": "filmora-test",
    "media": [
        {
            "d": "100GOPRO",
            "fs": [
                {
                    "n": "GX010001.MP4",
                    "cre": "1656931398",
                    "mod": "1656931398",
                    "s": "27469309",
                },
                {
                    "n": "GX010002.MP4",
                    "cre": "1657013120",
                    "mod": "1657013120",
                    "s": "47939086",
                },
            ],
        }
    ],
}


@dataclass
class FakeMetadata:
    """Minimal metadata object exposing file_size."""

    file_size: str


class FakeHttpCommands:
    """In-memory HTTP command double that records calls and forbids deletes."""

    def __init__(self, media_list: MediaList, download_root: Path) -> None:
        self.media_list = media_list
        self.download_root = download_root
        self.download_calls: list[tuple[str, Path | None]] = []
        self.delete_file = AsyncMock(side_effect=AssertionError("delete_file must never be called"))
        self.delete_all_media = AsyncMock(side_effect=AssertionError("delete_all_media must never be called"))
        self.delete_group = AsyncMock(side_effect=AssertionError("delete_group must never be called"))

    async def get_media_list(self) -> GoProResp[MediaList]:
        return GoProResp(
            protocol=GoProResp.Protocol.HTTP,
            status=ErrorCode.SUCCESS,
            data=self.media_list,
            identifier="gopro/media/list",
        )

    async def get_media_metadata(self, *, path: str) -> GoProResp[FakeMetadata]:
        sizes = {
            "100GOPRO/GX010001.MP4": "27469309",
            "100GOPRO/GX010002.MP4": "47939086",
        }
        return GoProResp(
            protocol=GoProResp.Protocol.HTTP,
            status=ErrorCode.SUCCESS,
            data=FakeMetadata(file_size=sizes.get(path, "0")),
            identifier="gopro/media/info",
        )

    async def download_file(self, *, camera_file: str, local_file: Path | None = None) -> GoProResp[Path]:
        self.download_calls.append((camera_file, local_file))
        assert local_file is not None
        local_file.parent.mkdir(parents=True, exist_ok=True)
        payload = f"clip:{camera_file}".encode("utf-8")
        local_file.write_bytes(payload)
        return GoProResp(
            protocol=GoProResp.Protocol.HTTP,
            status=ErrorCode.SUCCESS,
            data=local_file,
            identifier="Download File",
        )


class FakeCamera:
    """Camera double used by Filmora sync unit tests."""

    def __init__(self, media_list: MediaList, download_root: Path) -> None:
        self.http_command = FakeHttpCommands(media_list, download_root)

    async def __aenter__(self) -> FakeCamera:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def close(self) -> None:
        return None


def _media_list() -> MediaList:
    return MediaList(**MEDIA_LIST_PAYLOAD)


def _expected_date(timestamp: str) -> str:
    return filmora_sync.capture_date_from_timestamp(timestamp)


def test_date_sorting_into_yyyy_mm_dd_folders(tmp_path: Path) -> None:
    first_date = _expected_date("1656931398")
    second_date = _expected_date("1657013120")
    first_path = filmora_sync.local_clip_path(tmp_path, first_date, "100GOPRO/GX010001.MP4")
    second_path = filmora_sync.local_clip_path(tmp_path, second_date, "100GOPRO/GX010002.MP4")

    assert first_path == tmp_path / first_date / "GX010001.MP4"
    assert second_path == tmp_path / second_date / "GX010002.MP4"
    assert first_date != second_date
    assert first_path.parent.name == first_date
    assert second_path.parent.name == second_date


@pytest.mark.asyncio
async def test_sync_writes_clips_into_date_sorted_folders(tmp_path: Path) -> None:
    camera = FakeCamera(_media_list(), tmp_path)
    result = await filmora_sync.sync_media(camera, tmp_path, dry_run=False)

    first_date = _expected_date("1656931398")
    second_date = _expected_date("1657013120")
    assert (tmp_path / first_date / "GX010001.MP4").exists()
    assert (tmp_path / second_date / "GX010002.MP4").exists()
    assert {record.capture_date for record in result.records} == {first_date, second_date}


@pytest.mark.asyncio
async def test_dedup_skips_already_downloaded_clips_on_repeat_run(tmp_path: Path) -> None:
    camera = FakeCamera(_media_list(), tmp_path)
    first = await filmora_sync.sync_media(camera, tmp_path, dry_run=False)
    assert len(first.downloaded) == 2
    assert len(camera.http_command.download_calls) == 2

    second = await filmora_sync.sync_media(camera, tmp_path, dry_run=False)
    assert second.downloaded == []
    assert set(second.skipped) == {"100GOPRO/GX010001.MP4", "100GOPRO/GX010002.MP4"}
    assert len(camera.http_command.download_calls) == 2
    assert all(record.download_status == "skipped" for record in second.records)


@pytest.mark.asyncio
async def test_json_and_csv_manifests_include_required_fields(tmp_path: Path) -> None:
    camera = FakeCamera(_media_list(), tmp_path)
    await filmora_sync.sync_media(camera, tmp_path, dry_run=False)

    json_path = tmp_path / filmora_sync.JSON_MANIFEST_FILENAME
    csv_path = tmp_path / filmora_sync.CSV_MANIFEST_FILENAME
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert "clips" in payload
    assert len(payload["clips"]) == 2
    for clip in payload["clips"]:
        for field in filmora_sync.MANIFEST_FIELDS:
            assert field in clip
        assert clip["download_status"] == "downloaded"
        assert clip["file_size"] > 0

    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert list(rows[0].keys()) == list(filmora_sync.MANIFEST_FIELDS)
    for row in rows:
        for field in filmora_sync.MANIFEST_FIELDS:
            assert row[field]


@pytest.mark.asyncio
async def test_dry_run_does_not_download_files(tmp_path: Path) -> None:
    camera = FakeCamera(_media_list(), tmp_path)
    result = await filmora_sync.sync_media(camera, tmp_path, dry_run=True)

    assert camera.http_command.download_calls == []
    assert result.downloaded == []
    assert set(result.would_download) == {"100GOPRO/GX010001.MP4", "100GOPRO/GX010002.MP4"}
    first_date = _expected_date("1656931398")
    assert not (tmp_path / first_date / "GX010001.MP4").exists()
    assert not filmora_sync.state_file_path(tmp_path).exists()
    payload = json.loads((tmp_path / filmora_sync.JSON_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert {clip["download_status"] for clip in payload["clips"]} == {"would_download"}


@pytest.mark.asyncio
async def test_no_delete_apis_are_called_during_sync(tmp_path: Path) -> None:
    camera = FakeCamera(_media_list(), tmp_path)
    await filmora_sync.sync_media(camera, tmp_path, dry_run=False)
    await filmora_sync.sync_media(camera, tmp_path, dry_run=True)

    camera.http_command.delete_file.assert_not_called()
    camera.http_command.delete_all_media.assert_not_called()
    camera.http_command.delete_group.assert_not_called()


def test_source_never_invokes_camera_media_deletion() -> None:
    source = inspect.getsource(filmora_sync)
    forbidden = (
        "delete_file",
        "delete_all_media",
        "delete_group",
        "storage/delete",
        "media/delete",
        "--delete",
    )
    for token in forbidden:
        assert token not in source

    parser_source = inspect.getsource(filmora_sync.parse_arguments)
    assert "--delete" not in parser_source
    assert "add_argument" in parser_source
    args = filmora_sync.parse_arguments(["--dry-run"])
    assert not hasattr(args, "delete")


def test_usb_transport_selects_wired_gopro(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: dict[str, Any] = {}

    class FakeWired:
        def __init__(self, serial: str | None = None, **kwargs: Any) -> None:
            constructed["transport"] = "usb"
            constructed["serial"] = serial

    class FakeWireless:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("WirelessGoPro should not be constructed for USB transport")

    monkeypatch.setattr(filmora_sync, "WiredGoPro", FakeWired)
    monkeypatch.setattr(filmora_sync, "WirelessGoPro", FakeWireless)

    camera = filmora_sync.create_gopro("usb", identifier="1234")
    assert isinstance(camera, FakeWired)
    assert constructed == {"transport": "usb", "serial": "1234"}


def test_wifi_transport_selects_wireless_gopro(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: dict[str, Any] = {}

    class FakeWired:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("WiredGoPro should not be constructed for Wi-Fi transport")

    class FakeWireless:
        def __init__(
            self,
            target: str | None = None,
            host_wifi_interface: str | None = None,
            host_sudo_password: str | None = None,
            **kwargs: Any,
        ) -> None:
            constructed["transport"] = "wifi"
            constructed["target"] = target
            constructed["wifi_interface"] = host_wifi_interface

    monkeypatch.setattr(filmora_sync, "WiredGoPro", FakeWired)
    monkeypatch.setattr(filmora_sync, "WirelessGoPro", FakeWireless)

    camera = filmora_sync.create_gopro("wifi", identifier="5678", wifi_interface="wlan0")
    assert isinstance(camera, FakeWireless)
    assert constructed["transport"] == "wifi"
    assert constructed["target"] == "5678"
    assert constructed["wifi_interface"] == "wlan0"


@pytest.mark.asyncio
async def test_main_uses_usb_and_wifi_async_context_managers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[str] = []

    def fake_create(transport: str, identifier: str | None = None, **kwargs: Any) -> FakeCamera:
        used.append(transport)
        return FakeCamera(_media_list(), tmp_path)

    monkeypatch.setattr(filmora_sync, "create_gopro", fake_create)
    monkeypatch.setattr(filmora_sync, "setup_logging", lambda *args, **kwargs: MagicMock())

    usb_args = filmora_sync.parse_arguments(
        ["--transport", "usb", "--output-dir", str(tmp_path / "usb"), "-i", "1234", "--dry-run"]
    )
    wifi_args = filmora_sync.parse_arguments(
        ["--transport", "wifi", "--output-dir", str(tmp_path / "wifi"), "--identifier", "1234", "--dry-run"]
    )

    usb_result = await filmora_sync.main(usb_args)
    wifi_result = await filmora_sync.main(wifi_args)

    assert used == ["usb", "wifi"]
    assert usb_result is not None
    assert wifi_result is not None
    assert usb_args.identifier == "1234"
    assert wifi_args.dry_run is True


def test_cli_exposes_required_options_and_no_delete_flag() -> None:
    args = filmora_sync.parse_arguments(
        [
            "--output-dir",
            "C:/FilmoraOffload",
            "--transport",
            "usb",
            "-i",
            "0711",
            "--dry-run",
        ]
    )
    assert args.output_dir == Path("C:/FilmoraOffload")
    assert args.transport == "usb"
    assert args.identifier == "0711"
    assert args.dry_run is True
    help_text = filmora_sync.parse_arguments.__doc__ or ""
    assert "delete" not in help_text.lower()
