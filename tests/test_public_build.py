import json
from pathlib import Path

from scripts import build_desktop


def test_direct_build_script_uses_checkout_package(tmp_path):
    import os
    import subprocess
    import sys

    shadow = tmp_path / "qq_digest"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    script = Path(build_desktop.__file__).resolve()
    probe = (
        "import runpy; "
        f"runpy.run_path({str(script)!r}, run_name='build_probe'); "
        "import qq_digest; print(qq_digest.__file__)"
    )
    result = subprocess.check_output(
        [sys.executable, "-c", probe], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)}, text=True,
    )
    assert Path(result.strip()).resolve() == build_desktop.PROJECT / "qq_digest" / "__init__.py"


def test_public_command_excludes_bridge_and_bundles_profile(tmp_path):
    command = build_desktop.build_command(tmp_path, public=True, version='0.2.0-beta.1')
    assert 'qq_digest.ai.bridge' not in command
    assert '--runtime-hook' in command
    assert 'sys._qq_digest_public_build = True' in (tmp_path / 'public_runtime_hook.py').read_text()
    profile = json.loads((tmp_path / 'distribution.json').read_text(encoding='utf-8'))
    assert profile == {'edition': 'cockpit-only', 'version': '0.2.0-beta.1'}
    assert any('distribution.json;qq_digest' in value for value in command)


def test_desktop_build_bundles_mycortex_actions(tmp_path):
    command = build_desktop.build_command(tmp_path)
    template = build_desktop.PROJECT / 'qq_digest' / 'web' / 'templates' / 'mycortex_actions.html'
    assert f'{template};qq_digest/web/templates' in command


def test_public_finalize_does_not_copy_launcher_or_register_owner(tmp_path, monkeypatch):
    release = tmp_path / 'payload'
    release.mkdir()
    (release / 'QQDigestDesktop.exe').write_bytes(b'synthetic program')
    from qq_digest.desktop_releases import ReleaseRegistry
    monkeypatch.setattr(ReleaseRegistry, 'register', lambda *args: (_ for _ in ()).throw(AssertionError('owner registry accessed')))
    build_desktop.finalize_release(release, tmp_path / 'private.yaml', public=True, version='0.2.0-beta.1')
    assert not (release / 'launcher.json').exists()
    manifest = json.loads((release / 'release.json').read_text(encoding='utf-8'))
    assert manifest['compatibility'] == 'archive-2026-10-06-deepseek-only'
    assert manifest['backend_id'].endswith('-cockpit-only')
    assert manifest['version'] == '0.2.0-beta.1'


def test_desktop_build_declares_per_monitor_dpi_awareness(tmp_path):
    from xml.etree import ElementTree as ET

    for public in (False, True):
        command = build_desktop.build_command(tmp_path, public=public)
        manifest = ET.parse(command[command.index("--manifest") + 1])
        dpi = manifest.find(".//{http://schemas.microsoft.com/SMI/2016/WindowsSettings}dpiAwareness")
        assert dpi is not None and dpi.text.split(",")[0] == "PerMonitorV2"
        level = manifest.find(".//{urn:schemas-microsoft-com:asm.v3}requestedExecutionLevel")
        assert level.attrib == {"level": "asInvoker", "uiAccess": "false"}
