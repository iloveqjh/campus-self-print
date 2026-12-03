import io
from pathlib import Path
from struct import pack, pack_into
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from backend.app import uploads
from backend.app.main import create_app
from backend.tests.test_api import OTHER_STUDENT, STUDENT, pdf_bytes


def upload(client, filename, data):
    return client.post("/api/files", headers=STUDENT, files={"file": (filename, data, "application/octet-stream")})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "_find_soffice", lambda root: None)
    with TestClient(create_app(tmp_path)) as running:
        yield running


def office_archive(relationship=None, extra_part=None, compat_mode=None):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", '<Types><Override PartName="/word/document.xml" '
                         'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("word/document.xml", "<document/>")
        if compat_mode is not None:
            archive.writestr("word/settings.xml", '<w:settings xmlns:w="http://schemas.openxmlformats.org/'
                             'wordprocessingml/2006/main"><w:compat><w:compatSetting w:name="compatibilityMode" '
                             f'w:val="{compat_mode}"/></w:compat></w:settings>')
        if relationship:
            archive.writestr("word/_rels/document.xml.rels", f'<Relationships><Relationship TargetMode="External" '
                             f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{relationship}" '
                             'Target="https://example.invalid/" /></Relationships>')
        if extra_part:
            archive.writestr(extra_part, "unsupported")
    return output.getvalue()


def compound_word(*, word_flags=0x0200, table_name="1Table", storage_name=""):
    # Minimal CFB for preflight tests. Two regular streams avoid mini-stream setup.
    end_of_chain, free_sector, fat_sector = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")
    pack_into("<5H", header, 24, 0x003E, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 0, 0, 4096, end_of_chain, 0, end_of_chain, 0)
    pack_into("<109I", header, 76, 1, *([free_sector] * 108))

    def directory_entry(name, kind, start=end_of_chain, size=0, *, left=free_sector, right=free_sector, child=free_sector):
        entry = bytearray(128)
        encoded = (name + "\0").encode("utf-16-le")
        entry[:len(encoded)] = encoded
        pack_into("<HBB3I", entry, 64, len(encoded), kind, 1, left, right, child)
        pack_into("<IQ", entry, 116, start, size)
        return entry

    directory = (
        directory_entry("Root Entry", 5, child=1)
        + directory_entry("WordDocument", 2, 2, 4096, left=2)
        + directory_entry(table_name, 2, 10, 4096, right=3 if storage_name else free_sector)
        + (directory_entry(storage_name, 1) if storage_name else bytearray(128))
    )
    fat = pack("<128I", end_of_chain, fat_sector, *range(3, 10), end_of_chain,
               *range(11, 18), end_of_chain, *([free_sector] * 110))
    word = bytearray(4096)
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    pack_into("<H", word, 10, word_flags)
    return bytes(header + directory + fat + word + bytearray(4096))


def test_image_upload_uses_same_preview_quote_and_owner_workflow(client):
    source = io.BytesIO()
    with Image.new("RGBA", (128, 60), (30, 120, 220, 80)) as image:
        image.save(source, "PNG")
    response = upload(client, "图片.PNG", source.getvalue())
    assert response.status_code == 201, response.text
    meta = response.json()
    assert meta["name"] == "图片.PNG"
    assert meta["page_count"] == 1
    assert meta["converted_to_pdf"] is True
    assert client.get(f"/api/files/{meta['id']}", headers=STUDENT).json() == meta
    assert client.get(meta["preview_url"], headers=OTHER_STUDENT).status_code == 404
    preview = client.get(meta["preview_url"], headers=STUDENT)
    assert preview.headers["content-type"] == "application/pdf"
    page, = PdfReader(io.BytesIO(preview.content)).pages
    assert float(page.mediabox.width) == pytest.approx(595.28, abs=0.5)
    assert float(page.mediabox.height) == pytest.approx(841.89, abs=0.5)
    quote = client.post("/api/quotes", headers=STUDENT, json={"file_id": meta["id"], "pages": "1"})
    assert quote.status_code == 201, quote.text
    assert quote.json()["sheets"] == 1
    final = client.get(quote.json()["preview_url"], headers=STUDENT)
    assert len(PdfReader(io.BytesIO(final.content)).pages) == 1


def test_policy_and_input_rejection_when_office_converter_is_missing(client):
    policy = client.get("/api/file-policy").json()
    assert set(policy["upload_extensions"]) == {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
    assert policy["office_conversion_available"] is False
    for extension in ("doc", "docx"):
        result = upload(client, f"file.{extension}", office_archive())
        assert result.status_code == 503
        assert "学校电脑" in result.json()["detail"]
    assert upload(client, "file.exe", b"invalid office or PDF").status_code == 415
    assert upload(client, "image.png", b"corrupted image").status_code == 400
    assert upload(client, "preview.bin", pdf_bytes()).json()["converted_to_pdf"] is False


def test_office_preflight_blocks_active_parts_before_program_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "_find_soffice", lambda root: Path("test-soffice"))
    launches = []

    def convert(arguments, directory):
        launches.append(arguments)
        profile = (directory / "profile" / "user" / "registrymodifications.xcu").read_text(encoding="utf-8")
        assert "MacroSecurityLevel" in profile
        assert "--headless" in arguments
        (directory / "source.pdf").write_bytes(pdf_bytes())
        return 0

    monkeypatch.setattr(uploads, "_run_soffice", convert)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/file-policy").json()["office_conversion_available"] is True
        assert upload(client, "fail.docx", office_archive(relationship="image")).status_code == 400
        assert upload(client, "macro.docx", office_archive(extra_part="word/vbaProject.bin")).status_code == 400
        assert upload(client, "renamed.xlsx", office_archive()).status_code == 400
        assert not launches
        recovery = upload(client, "打印.docx", office_archive(relationship="hyperlink"))
        assert recovery.status_code == 201, recovery.text
        assert recovery.json()["converted_to_pdf"] is True
        assert recovery.json()["page_count"] == 3
        assert "--infilter=Office Open XML Text" in launches[0]
        old_docx = upload(client, "Word 2007.docx", office_archive(compat_mode=12))
        assert old_docx.status_code == 201, old_docx.text
        assert "--infilter=MS Word 2007 XML" in launches[1]
        assert len(launches) == 2
        assert list(tmp_path.glob("campus-convert-*")) == []


def test_legacy_word_validates_compound_before_conversion(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "_find_soffice", lambda root: Path("test-soffice"))
    launches = []

    def convert(arguments, directory):
        launches.append(arguments)
        (directory / "source.pdf").write_bytes(pdf_bytes())
        return 0

    monkeypatch.setattr(uploads, "_run_soffice", convert)
    with TestClient(create_app(tmp_path)) as client:
        assert ".doc" in client.get("/api/file-policy").json()["upload_extensions"]
        for filename, content, message in (
            ("renamed.doc", office_archive(), "Word 97–2003"),
            ("truncated.doc", uploads.COMPOUND_FILE_SIGNATURE, "Word 97–2003"),
            ("wrong-table.doc", compound_word(table_name="0Table"), "Word 97–2003"),
            ("password.doc", compound_word(word_flags=0x0300), "已加密"),
            ("active.doc", compound_word(storage_name="Macros"), "含宏"),
            ("ole.doc", compound_word(storage_name="ObjectPool"), "嵌入对象"),
            ("renamed.docx", compound_word(), "有效的 DOCX"),
            ("password.docx", compound_word(table_name="EncryptionInfo"), "已加密"),
            ("corrupt.docx", b"broken file", "无法读取这份 DOCX"),
        ):
            result = upload(client, filename, content)
            assert result.status_code == 400, (filename, result.text)
            assert message in result.json()["detail"], (filename, result.text)
        assert not launches

        result = upload(client, "三页样本.DOC", compound_word())
        assert result.status_code == 201, result.text
        assert result.json()["page_count"] == 3
        assert "--infilter=MS Word 97" in launches[0]


def test_converted_word_distinguishes_service_failure_and_missing_output(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "_find_soffice", lambda root: Path("test-soffice"))

    def unavailable(*_):
        raise OSError("converter not found")

    with TestClient(create_app(tmp_path)) as client:
        monkeypatch.setattr(uploads, "_run_soffice", unavailable)
        result = upload(client, "document.docx", office_archive())
        assert result.status_code == 503
        assert "学校电脑" in result.json()["detail"]

        monkeypatch.setattr(uploads, "_run_soffice", lambda *_: 0)
        result = upload(client, "document.docx", office_archive())
        assert result.status_code == 422
        assert "没能生成打印预览" in result.json()["detail"]


@pytest.mark.parametrize(("extension", "image_format"), [("bmp", "BMP"), ("tif", "TIFF"), ("tiff", "TIFF")])
def test_scanned_image_formats(client, extension, image_format):
    image_bytes = io.BytesIO()
    with Image.new("RGB", (72, 100), "white") as image:
        image.save(image_bytes, image_format)
    result = upload(client, f"扫描件.{extension}", image_bytes.getvalue())
    assert result.status_code == 201, result.text
    assert result.json()["page_count"] == 1
    assert result.json()["converted_to_pdf"] is True


def opendocument(kind, body="", manifest=""):
    office = uploads.ODF_NAMESPACE + "office:1.0"
    draw = uploads.ODF_NAMESPACE + "drawing:1.0"
    manifest_ns = uploads.ODF_NAMESPACE + "manifest:1.0"
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", f"application/vnd.oasis.opendocument.{kind}")
        archive.writestr("content.xml", f'<o:document-content xmlns:o="{office}" xmlns:draw="{draw}" '
                         'xmlns:xlink="http://www.w3.org/1999/xlink">'
                         f'<o:body><o:{kind}>{body}</o:{kind}></o:body></o:document-content>')
        archive.writestr("META-INF/manifest.xml", f'<m:manifest xmlns:m="{manifest_ns}">'
                         f'<m:file-entry m:full-path="/" m:media-type="application/vnd.oasis.opendocument.{kind}"/>'
                         f'{manifest}</m:manifest>')
    return output.getvalue()


@pytest.mark.parametrize(("extension", "kind", "input_filter"), [
    ("odt", "text", "writer8"), ("ods", "spreadsheet", "calc8"), ("odp", "presentation", "impress8"),
])
def test_opendocument_validates_type_and_active_content(tmp_path, monkeypatch, extension, kind, input_filter):
    monkeypatch.setattr(uploads, "_find_soffice", lambda root: Path("test-soffice"))
    launches = []

    def convert(arguments, directory):
        launches.append(arguments)
        (directory / "source.pdf").write_bytes(pdf_bytes())
        return 0

    monkeypatch.setattr(uploads, "_run_soffice", convert)
    with TestClient(create_app(tmp_path)) as running:
        assert "." + extension in running.get("/api/file-policy").json()["upload_extensions"]
        for contents in (
            opendocument("graphics"),
            opendocument(kind, '<draw:object xlink:href="Object%201"/>'),
            opendocument(kind, '<draw:image xlink:href="https://example.invalid/image.png"/>'),
            opendocument(kind, manifest="<m:file-entry><m:encryption-data/></m:file-entry>"),
        ):
            assert upload(running, f"file.{extension}", contents).status_code == 400
        assert launches == []
        uploaded = upload(running, f"file.{extension}", opendocument(kind))
        assert uploaded.status_code == 201, uploaded.text
        assert f"--infilter={input_filter}" in launches[0]
