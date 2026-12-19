import json
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_public_metadata_and_home_assistant_layout():
    repository = json.loads((ROOT / "repository.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "custom_components/water_meter_ai_lite/manifest.json").read_text(encoding="utf-8"))
    app = yaml.safe_load((ROOT / "water-meter-ai-lite/config.yaml").read_text(encoding="utf-8"))
    assert repository["url"] == "https://github.com/walkera60/water-meter-ai-lite"
    assert hacs["name"] == "Water Meter AI Lite"
    assert hacs["homeassistant"] == "2024.10.0"
    assert manifest["version"] == app["version"] == "1.0.0-beta.1"
    assert app["slug"] == "water-meter-ai-lite"
    assert app["options"]["camera_url"] == "http://water-meter-cam.local:8080/"
    assert "camera_url" in app["schema"]


def test_dashboard_examples_are_valid_yaml_and_have_no_private_helper_entities():
    for path in (ROOT / "dashboards").glob("*.yaml"):
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert value
        content = path.read_text(encoding="utf-8")
        assert "input_boolean." not in content
        assert "192.168." not in content


def test_release_firmware_uses_only_local_secret_references_and_utc():
    firmware = (ROOT / "esphome/water-meter-cam.yaml").read_text(encoding="utf-8")
    assert "timezone: UTC" in firmware
    assert "use_address:" not in firmware
    assert "!secret wifi_password" in firmware


def test_public_tree_contains_no_private_network_literals_or_credentials():
    disallowed = ("192" + ".168.50.", "192" + ".168.1.50", "ghp" + "_", "github_pat" + "_", "PRIVATE KEY" + "-----")
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() in {".onnx", ".pyc"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        assert not any(value in text for value in disallowed), str(path)


def test_archive_card_has_no_installation_boolean_and_stable_image_cache_identity():
    source = (ROOT / "dashboard_resources/water-meter-archive-card.js").read_text(encoding="utf-8")
    assert "input_boolean." not in source
    assert "this._displayedPath" in source
    assert 'searchParams.set("_"' not in source
    assert 'url.searchParams.set("archive_image", path)' in source
