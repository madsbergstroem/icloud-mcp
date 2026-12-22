"""The privacy gate: denylist loading, generic-format reality checks, image text extraction and OCR plumbing.

Literals in this file are chosen so the gate itself stays green on it: anything that must look real
(a valid IBAN, a consumer mail address, a non-sequential phone number) is built from pieces.
"""
import importlib.util
import os
import struct
import zlib

SPEC = importlib.util.spec_from_file_location(
    "privacy_check", os.path.join(os.path.dirname(__file__), "..", "dev", "privacy_check.py"))
pc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pc)


def test_canary_name_and_token_are_flagged():
    assert any("canary" in h for h in pc.scan("note.txt", f"All set for {pc.CANARY_NAME} tomorrow\n"))
    assert any("canary" in h for h in pc.scan("note.txt", f"ref {pc.CANARY_TOKEN}\n"))


def test_clean_text_passes():
    assert pc.scan("x.txt", "Ordinary words about unit tests, see example.org for details.\n") == []


def test_denylist_from_env(monkeypatch):
    monkeypatch.setenv("PRIVACY_DENYLIST", "Zebedee Testington")
    hits = pc.scan("x.txt", "a letter for zebedee testington arrived\n", pc.all_patterns())
    assert any("denylist" in h for h in hits)


def test_denylist_from_file(monkeypatch, tmp_path):
    f = tmp_path / "deny.txt"
    f.write_text("# a comment\nWaldo Hiddenname\n")
    monkeypatch.setattr(pc, "DENYLIST_FILE", str(f))
    hits = pc.scan("x.txt", "Waldo Hiddenname was here\n", pc.all_patterns())
    assert any("denylist" in h for h in hits)


def test_iban_reality_check():
    valid = "NL91" + "ABNA0417164300"          # the canonical example IBAN; passes mod-97
    assert any("IBAN" in h for h in pc.scan("x.txt", f"pay {valid} now\n"))
    assert pc.scan("x.txt", "pay NL00 BANK 0000 0000 00 now\n") == []   # same shape, fails mod-97: a fixture


def test_mail_reality_check():
    assert pc.scan("x.txt", "write to you@icloud.com, anna@clinic.example or a@b.com\n") == []
    real = "anna" + "@" + "gmail" + ".com"
    assert any("mail address" in h for h in pc.scan("x.txt", f"write to {real}\n"))


def test_phone_reality_check():
    assert pc.scan("x.txt", "call 06 1234 5678 or 06 9876 5432\n") == []   # sequential fakes
    real = "06 " + "5283" + " " + "9147"
    assert any("Dutch mobile" in h for h in pc.scan("x.txt", f"call {real}\n"))


def _png_with_text(text: str) -> bytes:
    def chunk(typ: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + typ + payload
                + struct.pack(">I", zlib.crc32(typ + payload) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"tEXt", b"Comment\x00" + text.encode())
            + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
            + chunk(b"IEND", b""))


def test_png_embedded_text_is_extracted():
    assert pc.CANARY_TOKEN in pc.embedded_text("x.png", _png_with_text(pc.CANARY_TOKEN))


def test_scan_image_reads_embedded_text(monkeypatch):
    monkeypatch.setattr(pc, "ocr_text", lambda path: "")
    hits = pc.scan_image("x.png", _png_with_text(pc.CANARY_TOKEN))
    assert any("canary" in h for h in hits)


def test_scan_image_fails_closed_without_an_ocr_engine(monkeypatch):
    monkeypatch.setattr(pc, "ocr_text", lambda path: None)
    monkeypatch.setenv("PRIVACY_OCR_REQUIRED", "1")
    hits = pc.scan_image("x.png", _png_with_text("nothing to see"))
    assert any("not OCR-scanned" in h for h in hits)


def test_scan_image_without_engine_only_notes_when_not_required(monkeypatch):
    monkeypatch.setattr(pc, "ocr_text", lambda path: None)
    monkeypatch.delenv("PRIVACY_OCR_REQUIRED", raising=False)
    assert pc.scan_image("x.png", _png_with_text("nothing to see")) == []


def test_scan_image_survives_ocr_line_splits(monkeypatch):
    # OCR split the canary name over two lines and invented a stray letter between the words.
    monkeypatch.setattr(pc, "ocr_text", lambda path: "Canary I\nPrivacytest")
    hits = pc.scan_image("x.png", _png_with_text("blank"))
    assert any("canary" in h for h in hits)


def _jpeg_with_exif(text: str) -> bytes:
    payload = b"Exif\x00\x00" + text.encode()
    seg = payload + b"\x00" * (2 + len(payload) % 2)
    app1 = b"\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg
    return b"\xff\xd8" + app1 + b"\xff\xda" + b"\x00" * 8


def test_jpeg_exif_text_is_extracted():
    assert pc.CANARY_TOKEN in pc.embedded_text("x.jpg", _jpeg_with_exif(pc.CANARY_TOKEN))


def test_jpeg_with_a_lying_length_field_is_safe():
    data = b"\xff\xd8\xff\xe1\xff\xff" + b"Exif\x00\x00short"
    assert pc.embedded_text("x.jpg", data) == ""


def _repo(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PRIVACY_OCR_REQUIRED", raising=False)
    ours = "fork" + "@" + "users.noreply.github.com"
    theirs = "upstream" + "@" + "example.org"

    def run(*args, email=ours):
        env = dict(os.environ, GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL=email)
        subprocess.run(["git", *args], check=True, capture_output=True, env=env)

    def commit(name, email=ours):
        (tmp_path / name).write_text("plain text\n")
        run("add", name, email=email)
        run("commit", "-q", "-m", name, email=email)

    run("init", "-q", "-b", "main")
    commit("base.txt")
    run("tag", "base")
    run("checkout", "-q", "-b", "upstream")
    commit("theirs.txt", email=theirs)            # someone else's commit, already public upstream
    run("checkout", "-q", "main")
    commit("ours.txt")
    run("merge", "-q", "--no-ff", "-m", "merge upstream", "upstream")
    return commit, theirs


def test_commits_merged_in_from_upstream_are_not_ours_to_check(tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch)
    assert pc.main("base") == 0, capsys.readouterr().out


def test_our_own_commits_are_still_checked(tmp_path, monkeypatch, capsys):
    commit, theirs = _repo(tmp_path, monkeypatch)
    commit("later.txt", email=theirs)             # on our first-parent line: a real problem
    assert pc.main("base") == 1
    assert "author email is not a GitHub noreply address" in capsys.readouterr().out
