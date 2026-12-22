"""Refuse private details in the repository: home-network addresses, personal home-folder paths, secret formats,
precise map coordinates — and personal data (names, addresses, mail addresses, phone numbers, IBANs), in text
files and inside images.

    python dev/privacy_check.py                 # every tracked file, text and images
    python dev/privacy_check.py origin/main     # also every line and image added by each commit since that ref, and its author
    python dev/privacy_check.py --self-test     # prove the gate still catches a planted (fake) canary, in text and in an image

The commit scan matters because a value added in one commit and removed in the next is still published with the
history — and a pushed commit stays reachable on GitHub even after a force-push, so personal data has to be
stopped before it is pushed, not cleaned up afterwards. That is why the same check runs as a pre-push hook
(dev/hooks/pre-push; `git config core.hooksPath dev/hooks` installs it).

Whose personal data? The denylist never lives in this repository — publishing it would publish the data. Entries
come from two places outside the tree:

  * the PRIVACY_DENYLIST environment variable (in CI: a repository secret), and
  * the file privacy-denylist.local.txt next to this script (gitignored, one literal entry per line, `#` comments).

Entries are matched literally and case-insensitively against file text, commit text and text read from images.
Generic formats that need no names — IBANs, mail addresses, Dutch mobile numbers — are recognised below, each
with a reality check so the made-up values fixtures live on stay allowed: an IBAN must pass mod-97, a phone
number must not be an obviously sequential fake, a mail address must not be a placeholder. Two fake canary
strings are always on the list: they exist only so --self-test and CI can prove the gate blocks, without anyone's
real data travelling anywhere. This file spells them in pieces so the check does not flag its own source.

Images are read two ways: text stored inside the file (PNG text chunks, JPEG comments and EXIF) and OCR over the
pixels (tesseract if installed, else the rapidocr venv described in CONTRIBUTING.md). Where the gate is
required — the pre-push hook and CI set PRIVACY_OCR_REQUIRED=1 — an image that cannot be OCR-scanned fails the
check: a gate that silently skips the exact file type that leaked once is not a gate. A plain local run without
an OCR engine prints a note per image instead, so the gap is visible rather than silent either way.
A line containing `privacy-ok` is skipped in text files: use it for deliberately generic test values (an address
from a private range that a test needs, for example). Placeholders such as `/Users/YOU/` are allowed as they are.
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

PATTERNS = [
    ("private network address",
     re.compile(r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])")),
    # latitude,longitude with 5+ decimals points at a single building; examples use a public landmark at 4 decimals
    ("precise map coordinates", re.compile(r"(?<![\d.])-?\d{1,3}\.\d{5,}\s*,\s*-?\d{1,3}\.\d{5,}(?!\d)")),
    ("home-folder path", re.compile(r"/Users/(?!YOU\b|you\b|Shared\b|<)[A-Za-z][\w.-]*|/home/(?!runner\b|user\b|<)[a-z][\w.-]*")),
    ("secret", re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
                          r"|xox[bap]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY")),
]

# Generic personal-data formats, each with its reality check (see the module docstring).
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")
_PHONE = re.compile(r"\b(?:\+31|0031|0)6[\s.-]?\d{4}[\s.-]?\d{4}\b")
_MAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PLACEHOLDER_LOCALS = {"you", "me", "test", "user", "someone", "name", "your", "a", "x", "noreply"}
_PLACEHOLDER_DOMAINS = ("example.org", "example.com", "example.net", "b.com")
_PLACEHOLDER_SUFFIXES = (".example", ".test", ".invalid", ".localhost")
# Public role addresses that are not anyone's personal data. GitHub's own support address is the one
# Dependabot puts in the Signed-off-by line of every commit it makes, so without this the gate fails
# every Dependabot pull request on a mail address that is not private.
_ALLOWED_MAILS = {"support@github.com"}

# Fake canaries, always active. Spelled in pieces so this source file does not contain them contiguously.
CANARY_NAME = "Canary" + " " + "Privacytest"
CANARY_TOKEN = "PRIVACY" + "-CANARY-" + "7Q2X"
CANARY_PATTERNS = [
    ("privacy canary", re.compile(re.escape(CANARY_NAME), re.IGNORECASE)),
    ("privacy canary", re.compile(re.escape(CANARY_TOKEN), re.IGNORECASE)),
]

DENYLIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "privacy-denylist.local.txt")
DENYLIST_TRACKED = "dev/privacy-denylist.local.txt"
NOREPLY = re.compile(r"(?:^|@)users\.noreply\.github\.com$|^noreply@github\.com$")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"}
ICON_EXTS = {".ico", ".icns"}   # generated from the logo; embedded-text scan only, OCR of a 32px icon reads nothing


def denylist_entries() -> list[str]:
    """The literal entries themselves, from outside the tree: the PRIVACY_DENYLIST env var and the local file."""
    entries: list[str] = []
    entries += [e.strip() for e in re.split(r"[,\n]", os.environ.get("PRIVACY_DENYLIST", "")) if e.strip()]
    try:
        with open(DENYLIST_FILE, encoding="utf-8") as fh:
            entries += [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except OSError:
        pass
    return entries


def denylist() -> list[re.Pattern]:
    return [re.compile(re.escape(e), re.IGNORECASE) for e in denylist_entries()]


def all_patterns() -> list[tuple[str, re.Pattern]]:
    return (list(PATTERNS) + list(CANARY_PATTERNS)
            + [("personal data (denylist)", rx) for rx in denylist()])


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def git_bytes(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def _mail_problems(where: str, n: int, line: str) -> list[str]:
    found = []
    for m in _MAIL.finditer(line):
        if m.group(0).lower() in _ALLOWED_MAILS:
            continue
        local, _, domain = m.group(0).partition("@")
        domain = domain.lower()
        labels = domain.split(".")
        if (local.lower() in _PLACEHOLDER_LOCALS or len(local) == 1 or domain in _PLACEHOLDER_DOMAINS
                or domain.startswith("example.") or "example" in labels
                or domain.endswith(_PLACEHOLDER_SUFFIXES) or len(labels[0]) == 1):
            continue
        found.append(f"{where}:{n}: mail address")
    return found


def _iban_problems(where: str, n: int, line: str) -> list[str]:
    found = []
    for m in _IBAN.finditer(line):
        s = re.sub(r"\s", "", m.group(0))
        if not 15 <= len(s) <= 34:
            continue
        digits = "".join(ch if ch.isdigit() else str(ord(ch) - 55) for ch in s[4:] + s[:4])
        if int(digits) % 97 == 1:      # mod-97: the checksum every real IBAN passes and fakes almost never do
            found.append(f"{where}:{n}: IBAN")
    return found


def _looks_fake_number(d: str) -> bool:
    if len(set(d)) == 1 or re.search(r"(.)\1{3}", d):
        return True
    steps = [int(b) - int(a) for a, b in zip(d, d[1:])]
    return all(s == 1 for s in steps) or all(s == -1 for s in steps)


def _phone_problems(where: str, n: int, line: str) -> list[str]:
    found = []
    for m in _PHONE.finditer(line):
        subscriber = re.sub(r"\D", "", m.group(0))[-8:]
        if len(subscriber) == 8 and _looks_fake_number(subscriber):
            continue
        found.append(f"{where}:{n}: Dutch mobile number")
    return found


def scan(where: str, text: str, patterns: list[tuple[str, re.Pattern]] | None = None) -> list[str]:
    if patterns is None:
        patterns = all_patterns()
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if "privacy-ok" in line:
            continue
        for what, rx in patterns:
            if rx.search(line):
                found.append(f"{where}:{n}: {what}")   # never the value itself: CI logs of a public repo are public
        found += _mail_problems(where, n, line)
        found += _iban_problems(where, n, line)
        found += _phone_problems(where, n, line)
    return found


# ---------- images ----------

def _png_text(data: bytes) -> str:
    out = []
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return ""
    pos = 8
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"tEXt":
            out.append(chunk.decode("latin-1", "replace"))
        elif ctype == b"zTXt":
            key, _, rest = chunk.partition(b"\0")
            try:
                out.append(key.decode("latin-1", "replace") + " " + zlib.decompress(rest[1:]).decode("utf-8", "replace"))
            except zlib.error:
                pass
        elif ctype == b"iTXt":
            out.append(chunk.decode("utf-8", "replace"))
        elif ctype == b"IEND":
            break
    return "\n".join(out)


def _printable(data: bytes) -> str:
    return "\n".join(m.group(0).decode("ascii") for m in re.finditer(rb"[\x20-\x7e]{6,}", data))


def _jpeg_text(data: bytes) -> str:
    out = []
    if data[:2] != b"\xff\xd8":
        return ""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xD9 or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if length < 2 or pos + 2 + length > len(data):
            break                                # malformed segment: the metadata is not trustworthy past here
        seg = data[pos + 4:pos + 2 + length]
        if marker == 0xFE:                       # comment
            out.append(seg.decode("utf-8", "replace"))
        elif marker == 0xE1 and seg[:4] in (b"Exif", b"http"):   # EXIF or XMP only
            out.append(_printable(seg))
        if marker == 0xDA:                       # start of scan data: metadata is over
            break
        pos += 2 + length
    return "\n".join(out)


def embedded_text(path: str, data: bytes) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".png":
        return _png_text(data)
    if ext in (".jpg", ".jpeg"):
        return _jpeg_text(data)
    return _printable(data[:65536])


_OCR_ENGINE: tuple[str, str | None] | None = None
_OCR_LOOKED = False
_RAPIDOCR_SNIPPET = ("from rapidocr_onnxruntime import RapidOCR; import sys; "
                     "res, _ = RapidOCR()(sys.argv[1]); print('\\n'.join(r[1] for r in res or []))")


def _ocr_engine() -> tuple[str, str | None] | None:
    global _OCR_ENGINE, _OCR_LOOKED
    if _OCR_LOOKED:
        return _OCR_ENGINE
    _OCR_LOOKED = True
    if shutil.which("tesseract"):
        _OCR_ENGINE = ("tesseract", None)
    else:
        venv_python = os.environ.get("PRIVACY_OCR_PYTHON") or os.path.expanduser("~/.cache/privacy-ocr-venv/bin/python")
        if os.path.exists(venv_python):
            _OCR_ENGINE = ("rapidocr", venv_python)
    return _OCR_ENGINE


def ocr_text(path: str) -> str | None:
    """OCR over the pixels, or None when no engine is available or the run failed."""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        if engine[0] == "tesseract":
            run = subprocess.run(["tesseract", path, "stdout", "--psm", "6"],
                                 capture_output=True, text=True, timeout=180)
        else:
            run = subprocess.run([engine[1], "-c", _RAPIDOCR_SNIPPET, path],
                                 capture_output=True, text=True, timeout=600)
        return run.stdout if run.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def scan_image(where: str, data: bytes, patterns: list[tuple[str, re.Pattern]] | None = None) -> list[str]:
    if patterns is None:
        patterns = all_patterns()
    problems = []
    text = embedded_text(where, data)
    if text:
        problems += _scan_image_text(f"{where} (embedded text)", text, patterns)
    ext = os.path.splitext(where)[1].lower()
    if ext in ICON_EXTS:
        return problems
    fd, tmp = tempfile.mkstemp(suffix=re.sub(r"[^.a-z0-9]", "", ext))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        words = ocr_text(tmp)
    finally:
        os.unlink(tmp)
    if words is None:
        if os.environ.get("PRIVACY_OCR_REQUIRED"):
            problems.append(f"{where}: image not OCR-scanned (no OCR engine available) — refusing")
        else:
            print(f"note: {where}: image not OCR-scanned (no OCR engine available)")
    elif words.strip():
        problems += _scan_image_text(f"{where} (image text)", words, patterns)
    return problems


def _scan_image_text(where: str, text: str, patterns: list[tuple[str, re.Pattern]]) -> list[str]:
    """Scan image text three ways, because OCR is noisy: as-is; whitespace-joined with one-letter tokens
    dropped (OCR splits one name over two lines and invents stray letters between the words); and squashed
    to a single token stream, matched against the literal canary/denylist entries squashed the same way."""
    problems = scan(where, text, patterns)
    tokens = [t for t in text.split() if len(t) > 1]
    joined = " ".join(tokens)
    if joined != text:
        problems += [p for p in scan(where, joined, patterns) if p not in problems]
    stream = "".join(re.findall(r"[A-Za-z0-9]+", joined)).lower()
    literals = [("privacy canary", CANARY_NAME), ("privacy canary", CANARY_TOKEN)]
    literals += [("personal data (denylist)", e) for e in denylist_entries()]
    for what, entry in literals:
        needle = "".join(t for t in re.findall(r"[A-Za-z0-9]+", entry) if len(t) > 1).lower()
        if needle and needle in stream:
            hit = f"{where}: {what}"
            if hit not in problems:
                problems.append(hit)
    return problems


# ---------- self-test ----------

def self_test() -> int:
    """Plant the fake canary in a text file and in a rendered image; the gate must flag both, and pass clean files."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("self-test: Pillow is required (pip install pillow)")
        return 1
    problems: list[str] = []
    patterns = all_patterns()
    with tempfile.TemporaryDirectory() as td:
        tpath = os.path.join(td, "canary.txt")
        with open(tpath, "w", encoding="utf-8") as fh:
            fh.write(f"Weekly notes for {CANARY_NAME}\nRef {CANARY_TOKEN}\n")
        with open(tpath, encoding="utf-8") as fh:
            if not scan(tpath, fh.read(), patterns):
                problems.append("self-test: canary text file was NOT flagged")
        cpath = os.path.join(td, "clean.txt")
        with open(cpath, "w", encoding="utf-8") as fh:
            fh.write("A perfectly ordinary line about unit tests and example.org addresses.\n")
        with open(cpath, encoding="utf-8") as fh:
            if scan(cpath, fh.read(), patterns):
                problems.append("self-test: clean text file was flagged")
        img = Image.new("RGB", (1500, 340), "white")
        draw = ImageDraw.Draw(img)
        font = None
        for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                          "/usr/share/fonts/TTF/DejaVuSans.ttf",
                          "/System/Library/Fonts/Supplemental/Arial.ttf"):
            if os.path.exists(candidate):
                font = ImageFont.truetype(candidate, 110)
                break
        if font is None:
            try:
                font = ImageFont.load_default(size=110)
            except TypeError:
                font = ImageFont.load_default()
        draw.text((40, 100), CANARY_NAME, fill="black", font=font)
        ipath = os.path.join(td, "canary.png")
        img.save(ipath)
        with open(ipath, "rb") as fh:
            hits = scan_image(ipath, fh.read(), patterns)
        if not any("canary" in h for h in hits):
            problems.append("self-test: canary image was NOT flagged")
        blank = Image.new("RGB", (400, 200), "white")
        bpath = os.path.join(td, "blank.png")
        blank.save(bpath)
        with open(bpath, "rb") as fh:
            if scan_image(bpath, fh.read(), patterns):
                problems.append("self-test: blank image was flagged")
    for p in problems:
        print(p)
    print("privacy self-test: FAILED" if problems else "privacy self-test: canary caught in text and image, clean files pass")
    return 1 if problems else 0


# ---------- main ----------

# Vendored third-party builds (minified, pinned, unchanged) are not ours to scan; their numbers look like coordinates
VENDORED = ("src/icloud_mcp/static/vendor/",)


def main(base: str | None) -> int:
    problems: list[str] = []
    patterns = all_patterns()
    tracked = git("ls-files").splitlines()
    if DENYLIST_TRACKED in tracked:
        problems.append(f"{DENYLIST_TRACKED}: the denylist must never be committed — it is the data the gate protects")
    for path in tracked:
        if path.startswith(VENDORED):
            continue
        try:
            data = open(path, "rb").read()
        except OSError:
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in IMAGE_EXTS or ext in ICON_EXTS:
            problems += scan_image(path, data, patterns)
        elif b"\0" not in data[:4096]:
            problems += scan(path, data.decode("utf-8", "replace"), patterns)
    if base:
        # Only the first-parent line: the commits made here. A merge from upstream brings in commits that are already public
        # there and cannot be changed without rewriting upstream's history; what they added is in the tree scanned above.
        for sha in git("rev-list", "--first-parent", f"{base}..HEAD").split():
            email = git("show", "-s", "--format=%ae", sha).strip()
            if not NOREPLY.search(email.lower()):
                problems.append(f"commit {sha[:8]}: author email is not a GitHub noreply address")
            current = "?"
            for line in git("show", "--format=", "--unified=0", "--no-color", sha).splitlines():
                if line.startswith("+++ "):
                    current = line[6:] if line.startswith("+++ b/") else line[4:]
                elif line.startswith("+") and not line.startswith("+++") and not current.startswith(VENDORED):
                    problems += [p.replace("<added>:1", f"commit {sha[:8]} {current}") for p in scan("<added>", line[1:], patterns)]
            problems += [p.replace("<message>", f"commit {sha[:8]} message") for p in scan("<message>", git("show", "-s", "--format=%B", sha), patterns)]
            for path in git("diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=A", sha).splitlines():
                if path.startswith(VENDORED):
                    continue
                if os.path.splitext(path)[1].lower() in IMAGE_EXTS or os.path.splitext(path)[1].lower() in ICON_EXTS:
                    try:
                        data = git_bytes("show", f"{sha}:{path}")
                    except subprocess.CalledProcessError:
                        continue
                    problems += scan_image(f"commit {sha[:8]} {path}", data, patterns)
    for p in problems:
        # A problem string holds only a path, a line number and a category — never a matched value
        # (that invariant is what scan() is built on), so printing one logs no sensitive data.
        # codeql[py/clear-text-logging-sensitive-data]
        print(p)
    print(f"privacy check: {len(problems)} problem(s)" if problems else "privacy check: clean")
    return 1 if problems else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        sys.exit(self_test())
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
