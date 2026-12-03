"""Convert supported uploads to the single PDF format consumed by the print queue."""

from __future__ import annotations

import io
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
from struct import error as StructError, unpack_from
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from fastapi import HTTPException
from olefile import DEFECT_INCORRECT, OleFileIO
from pypdf import PdfReader

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = ImageOps = None


MAX_BYTES = 30 * 1024 * 1024
MAX_PAGES = 500
MAX_IMAGE_PIXELS = 30_000_000
MAX_OFFICE_ARCHIVE_BYTES = 250 * 1024 * 1024
MAX_OFFICE_PARTS = 5000
MAX_OFFICE_METADATA_BYTES = 4 * 1024 * 1024
OFFICE_TIMEOUT_SECONDS = 45
OFFICE_CONVERTER_UNAVAILABLE = "学校电脑暂时无法转换 Word 等文档，请改传 PDF 或联系现场管理员。"
COMPOUND_FILE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
DOCX_MAIN_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
WORD_NAMESPACE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
ODF_NAMESPACE = "urn:oasis:names:tc:opendocument:xmlns:"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

IMAGE_FORMATS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP", ".bmp": "BMP", ".tif": "TIFF", ".tiff": "TIFF",
}
OFFICE_PARTS = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
ODF_KINDS = {".odt": "text", ".ods": "spreadsheet", ".odp": "presentation"}
PDF_FILTERS = {
    ".doc": "writer_pdf_Export", ".docx": "writer_pdf_Export", ".odt": "writer_pdf_Export", ".txt": "writer_pdf_Export",
    ".xlsx": "calc_pdf_Export", ".ods": "calc_pdf_Export", ".pptx": "impress_pdf_Export", ".odp": "impress_pdf_Export",
}
OFFICE_INPUT_FILTERS = {
    ".doc": "MS Word 97",
    ".docx": "Office Open XML Text",
    ".xlsx": "Calc Office Open XML",
    ".pptx": "Impress Office Open XML",
    ".odt": "writer8",
    ".ods": "calc8",
    ".odp": "impress8",
    ".txt": "Text (encoded):UTF8,LF,,,",
}

# A separate, untrusted profile for each conversion. School staff's normal
# LibreOffice profiles, trusted locations and certificates are never loaded.
OFFICE_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
 <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
  <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
 </item>
 <item oor:path="/org.openoffice.Office.Writer/Content/Update">
  <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
  <prop oor:name="Field" oor:op="fuse"><value>false</value></prop>
 </item>
 <item oor:path="/org.openoffice.Office.Calc/Content/Update">
  <prop oor:name="Link" oor:op="fuse"><value>1</value></prop>
 </item>
</oor:items>
"""


def _find_soffice(root: Path) -> Path | None:
    override = os.getenv("PRINT_SOFFICE", "").strip()
    if override:
        found = shutil.which(override)
        return Path(found).resolve() if found else None
    roots = [root / "tools" / "LibreOffice"]
    if os.name == "nt":
        roots.extend(Path(path) / "LibreOffice" for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
                     if (path := os.getenv(name)))
    names = ("soffice.com", "soffice.exe") if os.name == "nt" else ("soffice",)
    for directory in roots:
        for name in names:
            candidate = directory / "program" / name
            if candidate.is_file():
                return candidate.resolve()
    for name in names if os.name == "nt" else ("soffice", "libreoffice"):
        if found := shutil.which(name):
            return Path(found).resolve()
    return None


def upload_name(filename: str | None) -> tuple[str, str]:
    basename = re.sub(r"[\x00-\x1f]", "", (filename or "document.pdf").replace("\\", "/").rsplit("/", 1)[-1])
    basename = basename or "document.pdf"
    stem, extension = os.path.splitext(basename)
    name = stem[:160 - len(extension)] + extension if len(extension) < 12 else basename[:160]
    return name, extension.lower()


async def read_upload_bytes(file) -> bytearray:
    data = bytearray()
    while chunk := await file.read(1024 * 1024):
        data.extend(chunk)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "单个文件最大为 30 MB。")
    return data


def _pdf_page_count(data: bytes | bytearray) -> int:
    if not bytes(data[:1024]).lstrip().startswith(b"%PDF-"):
        raise HTTPException(400, "文件不是有效的 PDF，请重新导出后上传。")
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise HTTPException(400, "暂不支持加密或带密码的 PDF。")
        count = len(reader.pages)
    except HTTPException:
        raise
    except Exception as cause:
        raise HTTPException(400, "无法解析 PDF，请重新导出后上传。") from cause
    if not 1 <= count <= MAX_PAGES:
        raise HTTPException(400, f"可打印文件的页数必须在 1 到 {MAX_PAGES} 页之间。")
    return count


def _image_pdf(data: bytes | bytearray, extension: str) -> bytes:
    resolution = 180
    page_size = tuple(round(mm / 25.4 * resolution) for mm in (210, 297))
    margin = round(10 / 25.4 * resolution)
    print_area = tuple(dimension - 2 * margin for dimension in page_size)
    try:
        with Image.open(io.BytesIO(data), formats=(IMAGE_FORMATS[extension],)) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise HTTPException(413, "图片分辨率过高，请缩小后重新上传。")
            if getattr(original, "n_frames", 1) != 1:
                raise HTTPException(400, "请选择单张静态图片。")
            with ImageOps.exif_transpose(original) as oriented, Image.new("RGB", page_size, "white") as page:
                oriented.thumbnail(print_area, Image.Resampling.LANCZOS)
                # Enlarge small pictures to the print area while retaining their aspect ratio.
                with oriented.convert("RGBA") as rgba, ImageOps.contain(rgba, print_area, Image.Resampling.LANCZOS) as resized:
                    offset = ((page.width - resized.width) // 2, (page.height - resized.height) // 2)
                    page.paste(resized, offset, resized.getchannel("A"))
                buffer = io.BytesIO()
                page.save(buffer, "PDF", dpi=(resolution, resolution), quality=95)
                return buffer.getvalue()
    except Image.DecompressionBombError as cause:
        raise HTTPException(413, "图片分辨率过高，请缩小后重新上传。") from cause
    except (OSError, ValueError, SyntaxError) as cause:
        raise HTTPException(400, "无法读取图片，请检查文件与扩展名是否匹配。") from cause


def _office_metadata(archive: ZipFile, name: str) -> ElementTree.Element:
    data = archive.read(name)
    if b"<!DOCTYPE" in data.replace(b"\x00", b"").upper():
        raise ValueError("DTD is not permitted in Office metadata")
    return ElementTree.fromstring(data)


def _check_compound_word(data: bytes | bytearray, extension: str) -> None:
    format_message = ("无法读取 Word 文档。请确认它是 Word 97–2003 的 DOC 文件，或另存为 PDF。"
                      if extension == ".doc" else "文件不是有效的 DOCX，请用 Word 或 WPS 重新另存后上传。")
    if not data.startswith(COMPOUND_FILE_SIGNATURE):
        raise HTTPException(400, format_message)
    try:
        with OleFileIO(io.BytesIO(data), raise_defects=DEFECT_INCORRECT) as compound:
            if compound.exists("EncryptionInfo") or compound.exists("EncryptedPackage"):
                raise HTTPException(400, "此 Word 文档已加密，请解除打开密码或导出为 PDF 后上传。")
            if extension != ".doc":
                raise ValueError("not a DOCX package")
            entries = compound.listdir(streams=True, storages=True)
            if len(entries) > MAX_OFFICE_PARTS:
                raise HTTPException(413, "Word 文件结构过大，请先导出为 PDF。")
            if any(part.casefold() in {"macros", "objectpool", "vba", "_vba_project", "activex"}
                   for entry in entries for part in entry):
                raise HTTPException(400, "此 Word 文档含宏或嵌入对象，请先导出为 PDF。")
            with compound.openstream("WordDocument") as stream:
                # MS-DOC FibBase contains the Word signature, format version and stream flags.
                header = stream.read(32)
            signature, version = unpack_from("<HH", header)
            flags, = unpack_from("<H", header, 10)
            if len(header) != 32 or signature != 0xA5EC or version < 0x00C1 or flags & 0x0001:
                raise ValueError("not a Word 97–2003 document")
            if flags & 0x0100:
                raise HTTPException(400, "此 Word 文档已加密，请解除打开密码或导出为 PDF 后上传。")
            table = "1Table" if flags & 0x0200 else "0Table"
            with compound.openstream(table) as stream:
                if not stream.read(1):
                    raise ValueError("empty Word table stream")
    except (OSError, ValueError, IndexError, OverflowError, RecursionError, StructError) as cause:
        raise HTTPException(400, format_message) from cause


def _docx_uses_word_2007_filter(settings: ElementTree.Element) -> bool:
    modes = {node.get(f"{WORD_NAMESPACE}val") for node in settings.iter(f"{WORD_NAMESPACE}compatSetting")
             if node.get(f"{WORD_NAMESPACE}name") == "compatibilityMode"}
    return modes == {"12"}


def _check_opendocument(archive: ZipFile, extension: str, names: list[str]) -> None:
    parts = {part.filename: part for part in archive.infolist()}
    manifest_name = "META-INF/manifest.xml"
    if not {"mimetype", "content.xml", manifest_name}.issubset(parts):
        raise ValueError("missing OpenDocument package parts")
    kind = ODF_KINDS[extension]
    mime = f"application/vnd.oasis.opendocument.{kind}".encode("ascii")
    if parts["mimetype"].file_size != len(mime) or archive.read("mimetype") != mime:
        raise ValueError("OpenDocument MIME type does not match extension")
    if any(name.split("/", 1)[0] in {"basic", "scripts", "objectreplacements"}
           or re.match(r"object[ _-]?\d+(?:/|$)", name) for name in names):
        raise HTTPException(400, "此文档含脚本或嵌入对象，请先导出为 PDF。")

    xml_names = [name for name in (manifest_name, "content.xml", "styles.xml", "settings.xml") if name in parts]
    if sum(parts[name].file_size for name in xml_names) > MAX_OFFICE_METADATA_BYTES:
        raise HTTPException(413, "此文档的结构过大，请拆分后上传或导出为 PDF。")
    manifest = _office_metadata(archive, manifest_name)
    manifest_ns = f"{{{ODF_NAMESPACE}manifest:1.0}}"
    if manifest.tag != manifest_ns + "manifest" or not any(
        entry.get(manifest_ns + "full-path") == "/" and entry.get(manifest_ns + "media-type") == mime.decode("ascii")
        for entry in manifest.findall(manifest_ns + "file-entry")
    ):
        raise ValueError("OpenDocument manifest does not match MIME type")
    if manifest.find(f".//{manifest_ns}encryption-data") is not None:
        raise HTTPException(400, "此文档已加密，请解除打开密码或导出为 PDF 后上传。")

    office = f"{{{ODF_NAMESPACE}office:1.0}}"
    text_link = f"{{{ODF_NAMESPACE}text:1.0}}a"
    draw = f"{{{ODF_NAMESPACE}drawing:1.0}}"
    script_containers = {office + "scripts", office + "event-listeners"}
    blocked = {draw + "object", draw + "object-ole",
               draw + "applet", draw + "plugin", draw + "floating-frame"}
    for name in xml_names[1:]:
        xml = _office_metadata(archive, name)
        if name == "content.xml" and xml.find(f"{office}body/{office}{kind}") is None:
            raise ValueError("OpenDocument body does not match extension")
        for node in xml.iter():
            if (node.tag in blocked or (node.tag in script_containers and len(node))
                    or node.tag.startswith(f"{{{ODF_NAMESPACE}script:1.0}}")):
                raise HTTPException(400, "此文档含脚本或嵌入对象，请先导出为 PDF。")
            href = node.get(XLINK_HREF)
            if href and node.tag not in {text_link, draw + "a"}:
                link = urlsplit(href)
                target = unquote(link.path).removeprefix("./")
                if link.scheme or link.netloc or link.query or (target and target not in parts):
                    raise HTTPException(400, "此文档依赖外部文件，请先导出为 PDF。")


def _check_office_archive(data: bytes | bytearray, extension: str) -> str:
    input_filter = OFFICE_INPUT_FILTERS[extension]
    if extension == ".docx" and data.startswith(COMPOUND_FILE_SIGNATURE):
        _check_compound_word(data, extension)
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            parts = archive.infolist()
            if len(parts) > MAX_OFFICE_PARTS or sum(part.file_size for part in parts) > MAX_OFFICE_ARCHIVE_BYTES:
                raise HTTPException(413, "Office 文件解压后过大，请拆分后上传。")
            names = [part.filename.casefold() for part in parts]
            if len(set(names)) != len(names):
                raise ValueError("duplicate Office package parts")
            if extension not in ODF_KINDS and ("[content_types].xml" not in names or OFFICE_PARTS[extension] not in names):
                raise ValueError("invalid or mismatched OOXML container")
            metadata = []
            for part, name in zip(parts, names):
                path = PurePosixPath(name)
                if part.flag_bits & 1:
                    raise HTTPException(400, "文档已加密，请解除打开密码或导出为 PDF 后上传。")
                if path.is_absolute() or "\\" in name or ".." in path.parts or ":" in name:
                    raise ValueError("invalid Office container path")
                if any(piece in {"activex", "embeddings", "externallinks", "querytables"} for piece in path.parts) or any(
                    piece.startswith("vbaproject") or piece == "connections.xml" for piece in path.parts
                ):
                    raise HTTPException(400, "此 Office 文件含宏、嵌入对象或外部数据，请先导出为 PDF。")
                if (name == "[content_types].xml" or name.endswith(".rels")
                        or (extension == ".docx" and name == "word/settings.xml")):
                    metadata.append(part)
            if extension in ODF_KINDS:
                _check_opendocument(archive, extension, names)
                return input_filter
            if sum(part.file_size for part in metadata) > MAX_OFFICE_METADATA_BYTES:
                raise HTTPException(413, "Office 文件结构过大，请先导出为 PDF。")
            for part in metadata:
                xml = _office_metadata(archive, part.filename)
                if extension == ".docx" and part.filename.casefold() == "word/settings.xml":
                    if _docx_uses_word_2007_filter(xml):
                        input_filter = "MS Word 2007 XML"
                    continue
                found_docx_main = False
                for node in xml.iter():
                    kind = node.get("ContentType", "").casefold()
                    if "macroenabled" in kind or "vbaproject" in kind:
                        raise HTTPException(400, "此 Office 文件含宏，请先导出为 PDF。")
                    if node.get("TargetMode", "").casefold() == "external" and not node.get("Type", "").endswith("/hyperlink"):
                        raise HTTPException(400, "此 Office 文件链接了外部内容，请先导出为 PDF。")
                    if kind == DOCX_MAIN_CONTENT_TYPE and node.get("PartName", "").casefold() == "/word/document.xml":
                        found_docx_main = True
                if extension == ".docx" and part.filename.casefold() == "[content_types].xml" and not found_docx_main:
                    raise ValueError("missing DOCX main part declaration")
    except (BadZipFile, ElementTree.ParseError, CompressionError, EOFError, OSError,
            NotImplementedError, RuntimeError, ValueError) as cause:
        message = ("无法读取这份 DOCX，请用 Word 或 WPS 重新另存为 DOCX 或 PDF。" if extension == ".docx"
                   else "无法读取此文档，请检查文件格式或另存为 PDF。")
        raise HTTPException(400, message) from cause
    return input_filter


def _utf8_text(data: bytes | bytearray) -> bytes:
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            content = data.decode(encoding)
        except UnicodeError:
            continue
        if content.strip() and not re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", content):
            return content.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    raise HTTPException(400, "无法读取 TXT 内容，请另存为 UTF-8 编码的纯文本。")


def _run_soffice(arguments: list[str], directory: Path) -> int:
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with subprocess.Popen(arguments, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, **options) as process:
        try:
            return process.wait(timeout=OFFICE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as cause:
            if os.name == "nt":
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                try:
                    subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.kill()
            raise HTTPException(422, "转换用时过长，请将文件拆分或另存为 PDF 后上传。") from cause


def _office_pdf(data: bytes | bytearray, extension: str, soffice: Path, storage: Path) -> bytes:
    input_filter = OFFICE_INPUT_FILTERS[extension]
    if extension == ".txt":
        data = _utf8_text(data)
    elif extension == ".doc":
        _check_compound_word(data, extension)
    else:
        input_filter = _check_office_archive(data, extension)
    with TemporaryDirectory(prefix="campus-convert-", dir=storage, ignore_cleanup_errors=True) as name:
        directory = Path(name)
        profile = directory / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(OFFICE_PROFILE, encoding="utf-8")
        # This conversion process only needs the built-in formats. Suppress the
        # fresh profile's bundled help and shared extension registration.
        extensions = directory / "extensions"
        extensions.mkdir()
        document = directory / ("source" + extension)
        document.write_bytes(data)
        output = directory / "source.pdf"
        # Export at most one page more than the upload limit so a huge workbook
        # cannot generate an unbounded spool file or pass as a truncated upload.
        limit = f'{{"PageRange":{{"type":"string","value":"1-{MAX_PAGES + 1}"}}}}'
        arguments = [str(soffice), f"-env:UserInstallation={profile.as_uri()}",
                     f"-env:BUNDLED_EXTENSIONS={extensions.as_uri()}", f"-env:UNO_SHARED_PACKAGES_CACHE={extensions.as_uri()}",
                     "--headless", "--norestore", "--nodefault",
                     f"--infilter={input_filter}", "--convert-to", f"pdf:{PDF_FILTERS[extension]}:{limit}",
                     "--outdir", str(directory), str(document)]
        try:
            status = _run_soffice(arguments, directory)
        except OSError as cause:
            raise HTTPException(503, OFFICE_CONVERTER_UNAVAILABLE) from cause
        if status or not output.is_file():
            raise HTTPException(422, "文件已上传，但没能生成打印预览。请用原编辑软件导出为 PDF 后上传。")
        if output.stat().st_size > MAX_BYTES:
            raise HTTPException(413, "转换后的 PDF 超过 30 MB，请压缩或拆分文件。")
        return output.read_bytes()


class UploadConverter:
    def __init__(self, root: Path, storage: Path):
        self.soffice = _find_soffice(root)
        self.storage = storage
        self.conversions = BoundedSemaphore(2)

    def policy(self) -> dict:
        extensions = [".pdf"]
        if Image is not None:
            extensions.extend(IMAGE_FORMATS)
        if self.soffice is not None:
            extensions.extend(OFFICE_INPUT_FILTERS)
        return {"upload_extensions": extensions, "max_upload_bytes": MAX_BYTES,
                "office_conversion_available": self.soffice is not None}

    def format(self, data: bytes | bytearray, extension: str) -> tuple[bytes | bytearray, int, bool]:
        # Older clients could upload valid PDFs independently of their filename.
        if extension == ".pdf" or bytes(data[:1024]).lstrip().startswith(b"%PDF-"):
            return data, _pdf_page_count(data), False
        if extension in IMAGE_FORMATS:
            if Image is None:
                raise HTTPException(503, "这个打印点暂时无法转换图片，请先导出为 PDF。")
        elif extension in OFFICE_INPUT_FILTERS:
            if self.soffice is None:
                raise HTTPException(503, OFFICE_CONVERTER_UNAVAILABLE)
        else:
            raise HTTPException(415, "不支持此文件格式，请选择上传页列出的格式。")
        if not self.conversions.acquire(blocking=False):
            raise HTTPException(503, "文件转换繁忙，请稍等片刻再重新上传。")
        try:
            if extension in IMAGE_FORMATS:
                pdf = _image_pdf(data, extension)
            else:
                pdf = _office_pdf(data, extension, self.soffice, self.storage)
            return pdf, _pdf_page_count(pdf), True
        finally:
            self.conversions.release()
