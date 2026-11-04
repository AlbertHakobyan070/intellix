"""synced_folder (docs/contracts/M1.md §6.2): which cloud-sync provider, if any, a path lives in.

Imported from `cas` so that this module needs no database driver; `test_store.py` checks that `store` exposes the same function,
which is where the contract puts it.
"""
from __future__ import annotations

import pytest

from ds_agents.artifacts.cas import synced_folder
from tests.artifacts.support import make_link


@pytest.mark.parametrize(("folder", "provider"), [
    ("OneDrive", "OneDrive"), ("onedrive", "OneDrive"), ("OneDrive - Contoso", "OneDrive"), ("ONEDRIVE - Personal", "OneDrive"),
    ("Dropbox", "Dropbox"), ("DROPBOX", "Dropbox"), ("Google Drive", "Google Drive"), ("google drive", "Google Drive"),
    ("iCloudDrive", "iCloud Drive"), ("iCloud Drive", "iCloud Drive"), ("icloudDRIVE", "iCloud Drive")])
def test_a_folder_named_after_a_provider_is_synced(tmp_path, folder, provider):
    assert synced_folder(tmp_path / folder / "deep" / "file.bin") == provider


@pytest.mark.parametrize("folder", [
    "OneDriveish", "my-dropbox", "Google Drive Backup", "OneDrive -x", "Drop box", "iCloud", "onedriv"])
def test_a_folder_that_only_resembles_a_provider_is_not(tmp_path, folder):
    assert synced_folder(tmp_path / folder / "x") is None


def test_an_ordinary_path_is_not_synced(tmp_path):
    assert synced_folder(tmp_path / "cas") is None
    assert synced_folder(str(tmp_path)) is None                 # a str is as good as a Path


@pytest.mark.parametrize("variable", ["OneDrive", "OneDriveConsumer", "OneDriveCommercial"])
def test_the_folder_of_a_onedrive_variable_is_synced(tmp_path, monkeypatch, variable):
    monkeypatch.setenv(variable, str(tmp_path / "cloud"))
    assert synced_folder(tmp_path / "cloud") == "OneDrive"
    assert synced_folder(tmp_path / "cloud" / "a" / "b") == "OneDrive"
    assert synced_folder(tmp_path / "cloud2" / "a") is None                 # a sibling that shares the prefix
    assert synced_folder(tmp_path / "cloud" / ".." / "elsewhere") is None   # the path is resolved first


def test_an_empty_onedrive_variable_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("OneDrive", "")
    assert synced_folder(tmp_path / "x") is None


def test_a_link_into_a_synced_folder_is_synced(tmp_path):
    inside = tmp_path / "Dropbox" / "data"
    inside.mkdir(parents=True)
    link = tmp_path / "plain"
    make_link(link, inside)
    assert synced_folder(link / "file.bin") == "Dropbox"
