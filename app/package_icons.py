import gzip
import lzma
import plistlib
import re
import struct
import tarfile
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile


PLATFORMS = {"android": "Android", "ios": "iOS", "macos": "macOS", "windows": "Windows", "linux": "Linux"}
PACKAGE_TYPES = {
    "apk": "android", "ipa": "ios", "dmg": "macos", "pkg": "macos", "zip": "macos",
    "exe": "windows", "msi": "windows", "deb": "linux", "rpm": "linux", "appimage": "linux",
}
MAX_ICON = 8 * 1024 * 1024


def package_matches(path, extension):
    with path.open("rb") as source:
        header = source.read(16)
        if extension == "dmg":
            if path.stat().st_size < 512:
                return False
            source.seek(-512, 2)
            return source.read(4) == b"koly"
    if extension in {"ipa", "zip"}:
        with ZipFile(path) as archive:
            return bool(bundle_manifest(archive, extension))
    signatures = {"pkg": b"xar!", "exe": b"MZ", "msi": bytes.fromhex("D0CF11E0A1B11AE1"),
                  "deb": b"!<arch>\n", "rpm": b"\xed\xab\xee\xdb", "appimage": b"\x7fELF"}
    return header.startswith(signatures[extension]) and (extension != "appimage" or header[8:11] in (b"AI\x01", b"AI\x02"))


def bundle_manifest(archive, extension):
    pattern = r"Payload/[^/]+\.app/Info\.plist" if extension == "ipa" else r"(?:[^/]+/)?[^/]+\.app/Contents/Info\.plist"
    return next((entry for entry in archive.namelist() if re.fullmatch(pattern, entry)), None)


def zip_read(archive, entry, limit):
    if archive.getinfo(entry).file_size > limit:
        raise ValueError("Resource too large")
    with archive.open(entry) as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Resource too large")
    return data


def apple_icon(path, extension):
    with ZipFile(path) as archive:
        manifest = bundle_manifest(archive, extension)
        if not manifest:
            return
        metadata = plistlib.loads(zip_read(archive, manifest, 1024 * 1024))
        root = manifest.removesuffix("Info.plist")
        if extension == "zip":
            icon = PurePosixPath(metadata.get("CFBundleIconFile") or metadata.get("CFBundleIconName") or "AppIcon").name
            yield zip_read(archive, root + "Resources/" + (icon if icon.lower().endswith(".icns") else icon + ".icns"), MAX_ICON)
        else:
            primary = metadata.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {})
            names = primary.get("CFBundleIconFiles") or metadata.get("CFBundleIconFiles") or [metadata.get("CFBundleIconFile") or "AppIcon"]
            if not isinstance(names, list):
                return
            for name in reversed(names[-16:]):
                icon = PurePosixPath(name).name.removesuffix(".png")
                for suffix in ("@3x.png", "@2x.png", ".png"):
                    entry = root + icon + suffix
                    if entry in archive.NameToInfo:
                        yield zip_read(archive, entry, MAX_ICON)


def windows_icon(path):
    import pefile

    package = pefile.PE(str(path), fast_load=True)
    try:
        package.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        resources = package.DIRECTORY_ENTRY_RESOURCE.entries

        def records(kind):
            group = next((entry.directory.entries for entry in resources if entry.id == kind), [])
            return {entry.id: entry.directory.entries[0].data.struct for entry in group if entry.directory.entries}

        def read(record):
            if 0 < record.Size <= MAX_ICON:
                return package.get_data(record.OffsetToData, record.Size)
            return b""

        icons = records(3)
        for group in list(records(14).values())[:8]:
            data = read(group)
            if len(data) < 6 or data[:4] != b"\0\0\x01\0":
                continue
            count = min(64, int.from_bytes(data[4:6], "little"), (len(data) - 6) // 14)
            entries = struct.iter_unpack("<BBBBHHIH", data[6:6 + count * 14])
            for width, height, colors, reserved, planes, depth, _, identifier in sorted(entries, key=lambda entry: (entry[0] or 256, entry[5]), reverse=True):
                if identifier in icons and (image := read(icons[identifier])):
                    yield struct.pack("<HHHBBBBHHII", 0, 1, 1, width, height, colors, reserved, planes, depth, len(image), 22) + image
    finally:
        package.close()


def deb_icon(path):
    limit = 32 * 1024 * 1024
    with path.open("rb") as source:
        if source.read(8) != b"!<arch>\n":
            return
        for _ in range(16):
            header = source.read(60)
            if len(header) != 60 or header[58:] != b"`\n":
                return
            name = header[:16].strip().rstrip(b"/")
            size = int(header[48:58])
            if size < 0:
                return
            if name not in {b"data.tar", b"data.tar.gz", b"data.tar.xz", b"data.tar.zst"}:
                source.seek(size + size % 2, 1)
                continue
            if size > limit:
                return
            content = BytesIO(source.read(size))
            if name.endswith(b".zst"):
                from compression.zstd import ZstdFile
                decoder = ZstdFile
            else:
                decoder = gzip.GzipFile if name.endswith(b".gz") else lzma.LZMAFile if name.endswith(b".xz") else None
            if decoder:
                with (decoder(fileobj=content) if decoder is gzip.GzipFile else decoder(content)) as stream:
                    content = BytesIO(stream.read(limit + 1))
                if content.getbuffer().nbytes > limit:
                    return
            with tarfile.open(fileobj=content, mode="r:") as archive:
                candidates = []
                for entry in archive:
                    filename = entry.name.removeprefix("./")
                    if entry.isfile() and 0 < entry.size <= MAX_ICON and re.fullmatch(r"usr/share/(?:icons/[^/]+/[^/]+/apps|pixmaps)/[^/]+\.png", filename):
                        candidates.append(entry)
                for entry in sorted(candidates, key=lambda item: item.size, reverse=True)[:16]:
                    with archive.extractfile(entry) as image:
                        yield image.read(MAX_ICON + 1)
            return


def extract_package_icon(path, extension):
    from PIL import Image

    if extension in {"ipa", "zip"}:
        candidates = apple_icon(path, extension)
    elif extension == "exe":
        candidates = windows_icon(path)
    elif extension == "deb":
        candidates = deb_icon(path)
    else:
        return None
    try:
        for data in candidates:
            try:
                with Image.open(BytesIO(data), formats=("PNG", "ICO", "ICNS")) as icon:
                    if max(icon.size) > 1024:
                        continue
                    thumbnail = icon.convert("RGBA")
                    thumbnail.thumbnail((192, 192))
                    output = BytesIO()
                    thumbnail.save(output, format="PNG")
                    return output.getvalue()
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
    except Exception:
        return None
    finally:
        candidates.close()
    return None
