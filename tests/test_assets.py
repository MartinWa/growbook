import ast
import hashlib
import re
from pathlib import Path

import polib
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def test_every_marked_source_message_has_a_swedish_translation():
    messages = set()
    for folder in ("core", "diary", "garden", "economy", "growbook", "planner"):
        for path in (ROOT / folder).rglob("*.py"):
            if "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "_"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                ):
                    messages.add(node.args[0].value)
    for path in (ROOT / "templates").rglob("*.html"):
        source = path.read_text(encoding="utf-8")
        messages.update(re.findall(r"{%\s*translate\s+'([^']+)'(?:\s+as\s+\w+)?\s*%}", source))
    catalog = polib.pofile(str(ROOT / "locale" / "sv" / "LC_MESSAGES" / "django.po"))
    translated = {entry.msgid for entry in catalog if entry.translated()}
    assert messages <= translated, f"Missing Swedish translations: {messages - translated}"


def test_month_vignettes_are_committed_webp_within_budget():
    """One 2:1 picture per month in two sizes, small enough to stay decorative."""
    names = [
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    ]
    folder = ROOT / "static" / "images" / "calendar"
    for name in names:
        path = folder / f"{name}.webp"
        assert path.exists(), name
        assert path.stat().st_size <= 256 * 1024, name
        with Image.open(path) as image:
            assert image.format == "WEBP", name
            assert image.size == (1200, 600), name
        # Standard-density screens take the half-size file, so it ships beside the full one.
        half = folder / f"{name}-600.webp"
        assert half.exists(), name
        assert half.stat().st_size <= 96 * 1024, name
        assert half.stat().st_size < path.stat().st_size, name
        with Image.open(half) as image:
            assert image.format == "WEBP", name
            assert image.size == (600, 300), name
        # A re-export that regenerates one file without the other leaves two different
        # pictures behind, so the pair is compared on a coarse 16x8 grid.
        with Image.open(path) as image, Image.open(half) as half_image:
            full_grid = image.convert("RGB").resize((16, 8), Image.LANCZOS).tobytes()
            half_grid = half_image.convert("RGB").resize((16, 8), Image.LANCZOS).tobytes()
        assert max(abs(a - b) for a, b in zip(full_grid, half_grid, strict=True)) <= 40, name


def test_template_comments_close_on_their_own_line():
    """Django treats a {# ... #} pair as a comment only when both markers share a line,
    so a multi-line one is served to the reader."""
    for path in (ROOT / "templates").rglob("*.html"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            rest = line
            while "{#" in rest:
                _, _, tail = rest.partition("{#")
                _, closed, rest = tail.partition("#}")
                assert closed, f"{path.relative_to(ROOT)}:{number}: {line.strip()}"


def test_the_heading_font_is_preloaded_and_served_as_woff2():
    """Advertise the smaller heading font ahead of the stylesheet."""
    page = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    preload = 'rel="preload"'
    assert preload in page
    assert "fonts/barlow-condensed-regular.woff2" in page
    assert 'as="font"' in page and 'type="font/woff2"' in page
    # A font fetch is a CORS fetch even on the same origin, so the attribute decides reuse.
    assert "crossorigin" in page
    assert page.index(preload) < page.index("css/app.css")
    css = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")
    assert css.index("barlow-condensed-regular.woff2") < css.index("barlow-condensed-regular.ttf")
    woff2 = ROOT / "static" / "fonts" / "barlow-condensed-regular.woff2"
    ttf = ROOT / "static" / "fonts" / "barlow-condensed-regular.ttf"
    assert woff2.exists() and ttf.exists()
    assert woff2.stat().st_size < ttf.stat().st_size


def test_vendored_htmx_matches_its_documented_checksum():
    notice = (ROOT / "third_party" / "htmx" / "README.md").read_text(encoding="utf-8")
    expected = re.search(r"Script SHA-256: `([0-9a-f]{64})`", notice).group(1)
    actual = hashlib.sha256(
        (ROOT / "static" / "js" / "htmx-2.0.11.min.js").read_bytes()
    ).hexdigest()
    assert actual == expected
    assert (ROOT / "third_party" / "htmx" / "LICENSE").exists()


SWAGGER_DIR = "vendor/swagger-ui-5.36.0"
SWAGGER_FILES = ("swagger-ui-bundle.js", "swagger-ui.css")


def test_vendored_swagger_ui_matches_its_documented_checksums():
    notice = (ROOT / "third_party" / "swagger-ui" / "README.md").read_text(encoding="utf-8")
    for name in SWAGGER_FILES:
        expected = re.search(rf"`{name}` SHA-256: `([0-9a-f]{{64}})`", notice).group(1)
        actual = hashlib.sha256((ROOT / "static" / SWAGGER_DIR / name).read_bytes()).hexdigest()
        assert actual == expected, name
    assert (ROOT / "third_party" / "swagger-ui" / "LICENSE").exists()


def test_vendored_swagger_ui_references_only_files_it_ships():
    """A missing target makes collectstatic fail once WhiteNoise rewrites the reference."""
    folder = ROOT / "static" / SWAGGER_DIR
    for name in SWAGGER_FILES:
        source = (folder / name).read_text(encoding="utf-8")
        for reference in re.findall(r"sourceMappingURL=([^\s*]+)", source):
            assert (folder / reference).exists(), f"{name} references {reference}"


def test_the_stylesheet_is_generated_from_frontend_sources_only():
    """A word in a guide, test or Python identifier must never change shipped CSS."""
    source = (ROOT / "assets" / "app.css").read_text(encoding="utf-8")

    assert '@import "tailwindcss" source(none);' in source
    declared = re.findall(r'@source\s+"([^"]+)"', source)
    assert declared
    assert all(entry.startswith(("../templates/", "../static/")) for entry in declared), declared
    assert "@source not" not in source
