# HISTORICAL: MSI/CAB investigation only; the NuGet-based preparation flow does not use this reader.
"""Read external Cabinet names from MSI Media tables without invoking Windows Installer."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import pathlib
import sys


class MsiReadonly:
    def __init__(self) -> None:
        self.dll = ctypes.WinDLL("msi.dll")
        self.handle = wintypes.UINT
        # The second parameter is a persistence path. NULL opens the database read-only.
        self.dll.MsiOpenDatabaseW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(self.handle)]
        self.dll.MsiOpenDatabaseW.restype = wintypes.UINT
        self.dll.MsiDatabaseOpenViewW.argtypes = [self.handle, wintypes.LPCWSTR, ctypes.POINTER(self.handle)]
        self.dll.MsiDatabaseOpenViewW.restype = wintypes.UINT
        self.dll.MsiViewExecute.argtypes = [self.handle, self.handle]
        self.dll.MsiViewExecute.restype = wintypes.UINT
        self.dll.MsiViewFetch.argtypes = [self.handle, ctypes.POINTER(self.handle)]
        self.dll.MsiViewFetch.restype = wintypes.UINT
        self.dll.MsiViewClose.argtypes = [self.handle]
        self.dll.MsiViewClose.restype = wintypes.UINT
        self.dll.MsiRecordGetStringW.argtypes = [self.handle, wintypes.UINT, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.dll.MsiRecordGetStringW.restype = wintypes.UINT
        self.dll.MsiRecordGetInteger.argtypes = [self.handle, wintypes.UINT]
        self.dll.MsiRecordGetInteger.restype = ctypes.c_int
        self.dll.MsiRecordDataSize.argtypes = [self.handle, wintypes.UINT]
        self.dll.MsiRecordDataSize.restype = wintypes.UINT
        self.dll.MsiRecordReadStream.argtypes = [self.handle, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        self.dll.MsiRecordReadStream.restype = wintypes.UINT
        self.dll.MsiCloseHandle.argtypes = [self.handle]
        self.dll.MsiCloseHandle.restype = wintypes.UINT

    def check(self, rc: int, operation: str) -> None:
        if rc:
            raise OSError(rc, f"{operation} failed with MSI error {rc}")

    def record_string(self, record: int, column: int) -> str:
        required = wintypes.DWORD(0)
        rc = self.dll.MsiRecordGetStringW(record, column, None, ctypes.byref(required))
        if rc not in (0, 234):  # ERROR_MORE_DATA is expected for the sizing call.
            self.check(rc, "MsiRecordGetStringW(size)")
        buffer = ctypes.create_unicode_buffer(required.value + 1)
        capacity = wintypes.DWORD(len(buffer))
        self.check(self.dll.MsiRecordGetStringW(record, column, buffer, ctypes.byref(capacity)), "MsiRecordGetStringW(value)")
        return buffer.value

    def cabinets(self, msi_path: pathlib.Path) -> list[str]:
        database = self.handle()
        # A NULL persistence path is MSIDBOPEN_READONLY. No MSI install/administrative sequence is invoked.
        self.check(self.dll.MsiOpenDatabaseW(str(msi_path), None, ctypes.byref(database)), f"open {msi_path.name} read-only")
        view = self.handle()
        try:
            self.check(
                self.dll.MsiDatabaseOpenViewW(database, "SELECT `Cabinet` FROM `Media`", ctypes.byref(view)),
                f"open Media table in {msi_path.name}",
            )
            self.check(self.dll.MsiViewExecute(view, 0), f"query Media table in {msi_path.name}")
            result: list[str] = []
            while True:
                record = self.handle()
                rc = self.dll.MsiViewFetch(view, ctypes.byref(record))
                if rc == 259:  # ERROR_NO_MORE_ITEMS
                    break
                self.check(rc, f"fetch Media table in {msi_path.name}")
                try:
                    cabinet = self.record_string(record, 1)
                    if cabinet:
                        result.append(cabinet)
                finally:
                    self.dll.MsiCloseHandle(record)
            return result
        finally:
            if view.value:
                self.dll.MsiViewClose(view)
                self.dll.MsiCloseHandle(view)
            self.dll.MsiCloseHandle(database)

    def extract_cabinets(self, msi_path: pathlib.Path, cabinet_dir: pathlib.Path) -> list[dict[str, object]]:
        database = self.handle()
        self.check(self.dll.MsiOpenDatabaseW(str(msi_path), None, ctypes.byref(database)), f"open {msi_path.name} read-only")
        view = self.handle()
        extracted: list[dict[str, object]] = []
        try:
            self.check(
                self.dll.MsiDatabaseOpenViewW(database, "SELECT `Name` FROM `_Streams`", ctypes.byref(view)),
                f"open _Streams table in {msi_path.name}",
            )
            self.check(self.dll.MsiViewExecute(view, 0), f"query _Streams table in {msi_path.name}")
            # Only a leading '#' denotes a cabinet embedded in the MSI _Streams table.
            expected = {name[1:].casefold() for name in self.cabinets(msi_path) if name.startswith("#")}
            while True:
                record = self.handle()
                rc = self.dll.MsiViewFetch(view, ctypes.byref(record))
                if rc == 259:
                    break
                self.check(rc, f"fetch _Streams table in {msi_path.name}")
                try:
                    name = self.record_string(record, 1)
                    if name.lstrip("#").casefold() not in expected:
                        continue
                    basename = pathlib.Path(name.lstrip("#")).name
                    destination = (cabinet_dir / f"{msi_path.stem}-{basename}").resolve()
                    if not destination.is_relative_to(cabinet_dir.resolve()):
                        raise ValueError(f"unsafe MSI cabinet stream name: {name!r}")
                    digest = __import__("hashlib").sha256()
                    total = 0
                    with destination.open("wb") as output:
                        while True:
                            size = wintypes.DWORD(65536)
                            block = ctypes.create_string_buffer(size.value)
                            self.check(self.dll.MsiRecordReadStream(record, 1, block, ctypes.byref(size)), f"read stream {name}")
                            if not size.value:
                                break
                            content = block.raw[: size.value]
                            output.write(content)
                            digest.update(content)
                            total += size.value
                    extracted.append({"name": name, "file": destination.name, "size": total, "sha256": digest.hexdigest()})
                finally:
                    self.dll.MsiCloseHandle(record)
            missing = expected - {str(item["name"]).lstrip("#").casefold() for item in extracted}
            if missing:
                raise RuntimeError(f"cabinet stream(s) missing from {msi_path.name}: {', '.join(sorted(missing))}")
            return extracted
        finally:
            if view.value:
                self.dll.MsiViewClose(view)
                self.dll.MsiCloseHandle(view)
            self.dll.MsiCloseHandle(database)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: read-msi-cabinets.py <directory-with-msi-files>", file=sys.stderr)
        return 2
    root = pathlib.Path(sys.argv[1]).resolve()
    reader = MsiReadonly()
    rows = []
    for msi in sorted(root.glob("*.msi")):
        cabinets = reader.cabinets(msi)
        embedded = [name for name in cabinets if name.startswith("#")]
        streams = reader.extract_cabinets(msi, root / "sdk-cabinet-streams") if embedded else []
        by_name = {str(item["name"]).lstrip("#").casefold(): item for item in streams}
        for cabinet in cabinets:
            item = by_name.get(cabinet.lstrip("#").casefold())
            if item:
                rows.append({"msi": msi.name, "cabinet": cabinet, "payload": pathlib.Path(cabinet).stem + ".cab", "embedded": True, **item})
            else:
                # A .ca reference maps to a separately hosted .cab payload.
                rows.append({"msi": msi.name, "cabinet": cabinet, "payload": pathlib.Path(cabinet).stem + ".cab", "embedded": False})
    print(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""HISTORICAL: read-only MSI/CAB investigation helper; not used by preparation."""

