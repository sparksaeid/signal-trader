"""The built Mini App must carry nothing that exists only for development.

``miniapp/vite.config.ts`` has a dev-server plugin that mints a signed
``initData`` so the app can be opened in a plain browser, and to do that it
removes Telegram's own ``telegram-web-app.js`` from the page -- that script
replaces ``window.Telegram`` wholesale and will not accept an assignment to
``initData``.

Both of those are fine on a dev server and neither may ever ship. The plugin is
declared ``apply: 'serve'``, so ``vite build`` does not run it; this holds that
claim to the actual artefact rather than to the declaration, because the
declaration is one word and the consequence of getting it wrong is a production
Mini App that authenticates itself.
"""

from __future__ import annotations

import pathlib

import pytest

pytestmark = pytest.mark.unit

BUNDLE = pathlib.Path(__file__).resolve().parents[2] / "src/api/static/miniapp"

#: Strings that only the dev plugin produces. ``WebAppData`` is the salt the
#: signing key is derived from: if it ever appears in a browser bundle, the
#: token is being handled somewhere it must never be.
DEV_ONLY = ("initData signed for owner", "AAF_dev", "WebAppData")

built = pytest.mark.skipif(
    not (BUNDLE / "index.html").is_file(),
    reason="the Mini App is not built here; run: cd miniapp && npm run build",
)


@built
def test_the_real_telegram_bridge_survives_the_build() -> None:
    """The dev plugin strips it. The build must not.

    Without this script the app has no bridge inside Telegram either -- no
    theme, no viewport, no haptics, and an empty ``initData``, which reads on a
    phone as an app that will not sign in.
    """
    html = (BUNDLE / "index.html").read_text(encoding="utf-8")
    assert "telegram-web-app.js" in html


@built
def test_no_dev_stub_in_the_bundle() -> None:
    """A stub that reached production would authenticate anyone who opened it."""
    files = [BUNDLE / "index.html", *sorted(BUNDLE.glob("assets/*.js"))]
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle in DEV_ONLY:
            assert needle not in text, f"{path.name} carries the development stub: {needle!r}"


# ---------------------------------------------------------------------------
# How it is served, which is most of how fast it opens
# ---------------------------------------------------------------------------


@built
def test_hashed_assets_are_cached_for_a_year_and_the_html_is_not() -> None:
    """The two halves of one contract, and they must not be swapped.

    Every asset filename carries its own content hash, so the bytes behind a
    URL can never change and a year is honest. ``index.html`` is the manifest
    that names those hashes; caching it is how a deploy leaves a client asking
    for files that no longer exist.

    Without the header the browser falls back to heuristic freshness, which for
    a file modified minutes ago is about zero -- so every launch of the Mini App
    paid five conditional round trips to the VPS before it drew anything.
    """
    from fastapi.testclient import TestClient

    from src.api.app import create_app
    from src.config.settings import Settings

    client = TestClient(create_app(Settings()))
    asset = next((BUNDLE / "assets").glob("index-*.js"))

    served = client.get(f"/assets/{asset.name}")
    assert served.status_code == 200
    assert "immutable" in served.headers["cache-control"]
    assert "max-age=31536000" in served.headers["cache-control"]

    page = client.get("/")
    assert page.headers["cache-control"] == "no-store"


@built
def test_the_bundle_ships_no_source_maps() -> None:
    """Three megabytes of map beside a seven-hundred-kilobyte bundle.

    Nothing fetches them unless somebody opens devtools against the owner's
    phone, so this is not a load-time cost -- it is deploy weight on a link that
    is the slow part of this system, and it publishes the commented source of
    every module to anyone who asks for the URL.
    """
    maps = sorted(path.name for path in (BUNDLE / "assets").glob("*.map"))
    assert not maps, f"built with sourcemaps on: {maps}"


def test_the_container_copies_the_directory_vite_actually_builds() -> None:
    """The image used to copy ``/build/dist`` while Vite writes to ``/src``.

    The local build and every app test passed; only the final Docker COPY failed.
    Pin the two-stage contract so changing one side cannot quietly break CI.
    """
    dockerfile = BUNDLE.parents[3] / "docker" / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert "COPY --from=miniapp /src/api/static/miniapp/" in text
    assert "pyproject.toml uv.lock alembic.ini README.md" in text
