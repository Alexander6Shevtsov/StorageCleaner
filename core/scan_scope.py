import os
import plistlib
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Self

from core import macos_files
from core.errors import check_cancel
from models.scan_result import ScanScope, StorageCapacity


@dataclass(frozen=True, slots=True)
class Mount:
    path: Path
    source: str
    filesystem: str
    flags: int
    fsid: tuple[int, int]

    @classmethod
    def from_status(cls, status: macos_files.StatFS) -> Self:
        return cls(
            Path(os.fsdecode(status.mount_on)), os.fsdecode(status.mount_from),
            os.fsdecode(status.name), status.flags, tuple(status.fsid),
        )

    @property
    def local(self) -> bool:
        return bool(self.flags & macos_files.MNT_LOCAL)


class VolumeKind(StrEnum):
    INTERNAL = "internal"
    EXTERNAL = "external"
    NETWORK = "network"
    VIRTUAL = "virtual"


@dataclass(frozen=True, slots=True)
class Volume:
    mount: Mount
    kind: VolumeKind
    roles: tuple[str, ...] = ()
    group: str = ""
    capacity: StorageCapacity | None = None

    @property
    def browsable(self) -> bool:
        return not self.mount.flags & macos_files.MNT_NOBROWSE


def _diskutil(cancel: Event, *args: str) -> dict:
    check_cancel(cancel)
    deadline = monotonic() + 15
    with subprocess.Popen(
        ("/usr/sbin/diskutil", *args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as process:
        try:
            while True:
                check_cancel(cancel)
                try:
                    output, _ = process.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if monotonic() >= deadline:
                        raise OSError("Истекло время определения структуры накопителей.")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
    if process.returncode:
        raise OSError("macOS не предоставила сведения о накопителях. Повторите сканирование.")
    return plistlib.loads(output)


def mounts() -> tuple[Mount, ...]:
    return tuple(Mount.from_status(status) for status in macos_files.mounted_filesystems())


def describe_volumes(
    mounted: tuple[Mount, ...], physical: dict, internal: dict, apfs: dict, groups: dict,
) -> tuple[Volume, ...]:
    internal_disks = set(internal["WholeDisks"])
    device_kinds: dict[str, VolumeKind] = {}
    for disk in physical["AllDisksAndPartitions"]:
        kind = VolumeKind.INTERNAL if disk["DeviceIdentifier"] in internal_disks else VolumeKind.EXTERNAL
        for row in (disk, *disk.get("Partitions", ())):
            device_kinds[row["DeviceIdentifier"]] = kind
    group_by_device = {
        member["DeviceIdentifier"]: group["APFSVolumeGroupUUID"]
        for container in groups["Containers"]
        for group in container.get("VolumeGroups", ())
        for member in group["Volumes"]
    }
    apfs_volumes = {}
    snapshots = {}
    for container in apfs["Containers"]:
        kinds = {device_kinds.get(store["DeviceIdentifier"]) for store in container["PhysicalStores"]}
        kind = kinds.pop() if len(kinds) == 1 else None
        capacity = StorageCapacity(
            container["APFSContainerUUID"], container["CapacityCeiling"], container["CapacityFree"],
        )
        for volume in container["Volumes"]:
            device = volume["DeviceIdentifier"]
            apfs_volumes[device] = (
                kind or VolumeKind.VIRTUAL, tuple(volume["Roles"]), group_by_device.get(device, ""), capacity,
            )
    for disk in physical["AllDisksAndPartitions"]:
        for volume in disk.get("APFSVolumes", ()):
            for snapshot in volume.get("MountedSnapshots", ()):
                snapshots[snapshot["SnapshotBSD"]] = volume["DeviceIdentifier"]

    volumes = []
    for mount in mounted:
        device = mount.source.removeprefix("/dev/")
        # An APFS snapshot has one additional BSD slice component.
        parent, marker, slice_number = device.rpartition("s")
        is_snapshot = device in snapshots or (
            marker == "s" and slice_number.isdecimal() and parent in apfs_volumes
        )
        origin = snapshots.get(device, parent if is_snapshot else device)
        kind, roles, group, capacity = apfs_volumes.get(
            origin, (device_kinds.get(device, VolumeKind.VIRTUAL), (), "", None),
        )
        if mount.filesystem in {"autofs", "devfs", "devicefs", "fdesc", "volfs", "tmpfs"}:
            kind = VolumeKind.VIRTUAL
        elif not mount.local:
            kind = VolumeKind.NETWORK
        elif mount.filesystem == "apfs" and origin not in apfs_volumes:
            kind = VolumeKind.VIRTUAL
        if is_snapshot and (mount.path != Path("/") or roles != ("System",)):
            roles = ("Snapshot",)
        volumes.append(Volume(mount, kind, roles, group, capacity))
    return tuple(volumes)


def discover_volumes(cancel: Event, mounted: tuple[Mount, ...]) -> tuple[Volume, ...]:
    return describe_volumes(
        mounted, _diskutil(cancel, "list", "-plist", "physical"),
        _diskutil(cancel, "list", "-plist", "internal", "physical"),
        _diskutil(cancel, "apfs", "list", "-plist"),
        _diskutil(cancel, "apfs", "listVolumeGroups", "-plist"),
    )


def selected_apfs_capacities(cancel: Event, volume_uuids: set[str]) -> tuple[StorageCapacity, ...]:
    if not volume_uuids:
        return ()
    containers = _diskutil(cancel, "apfs", "list", "-plist")["Containers"]
    return tuple(
        StorageCapacity(container["APFSContainerUUID"], container["CapacityCeiling"], container["CapacityFree"])
        for container in containers
        if any(volume.get("APFSVolumeUUID", "").upper() in volume_uuids for volume in container["Volumes"])
    )


def automatic_volumes(scope: ScanScope, volumes: tuple[Volume, ...]) -> tuple[Volume, ...]:
    boot = next((volume for volume in volumes if volume.mount.path == Path("/")), None)
    if scope == ScanScope.MAC and (
        boot is None or boot.mount.filesystem == "apfs" and (
            boot.roles != ("System",) or not boot.group or not any(
                volume.group == boot.group and volume.roles == ("Data",)
                and volume.kind == boot.kind for volume in volumes
            )
        )
    ):
        raise OSError("Не удалось подтвердить системный том и связанный том данных macOS.")
    kind = VolumeKind.INTERNAL if scope == ScanScope.MAC else VolumeKind.EXTERNAL
    return tuple(
        volume for volume in volumes if volume.kind == kind and (
            (
                scope == ScanScope.MAC and boot is not None
                and (volume is boot or volume.group == boot.group
                     and bool(boot.group) and volume.roles == ("Data",))
            )
            or (not volume.roles and volume.browsable and volume.mount.path != Path("/"))
        )
    )
