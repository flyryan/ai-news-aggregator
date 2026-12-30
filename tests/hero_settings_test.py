"""One tracked file names the hero image model, for the workflow and the host.

The workflow used to pin the model in its own text and the host had its own
copy in an ignored file, so the two drifted. Both now read
config/hero_image.yaml.

  python3 -m unittest tests.hero_settings_test -v
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from agents.config import EnvVarError, ImageProviderConfig
from generators.hero_settings import SETTINGS_PATH, apply_to, load_hero_config

ROOT = Path(__file__).resolve().parents[1]
MODEL = "google/gemini-nano-banana-3"
SECRET_IMAGE = {"mode": "openrouter", "api_key": "k", "model": "from-the-secret",
                "display_name": "From the secret", "quality": "high"}


class SettingsFileTest(unittest.TestCase):
    def test_the_production_values(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-test"}):
            config = load_hero_config()
        self.assertEqual(("openrouter", MODEL, "Nano Banana 3", "sk-test"),
                         (config.mode, config.model, config.display_name, config.api_key))

    def test_a_missing_key_is_an_error_and_not_another_provider(self):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        with patch.dict(os.environ, env, clear=True), self.assertRaises(EnvVarError):
            load_hero_config()

    def test_the_file_holds_no_key(self):
        self.assertEqual("${OPENROUTER_API_KEY}",
                         yaml.safe_load(SETTINGS_PATH.read_text())["api_key"])


class RegenerateHeroTest(unittest.TestCase):
    """regenerate_hero.py keeps the caller's key and provider, and takes the
    model from the file when the provider is the one the file describes."""

    def test_same_provider_takes_the_model(self):
        config = apply_to(ImageProviderConfig(**SECRET_IMAGE))
        self.assertEqual((MODEL, "Nano Banana 3", "k", "high"),
                         (config.model, config.display_name, config.api_key, config.quality))

    def test_another_provider_is_left_alone(self):
        native = ImageProviderConfig(mode="native", api_key="g", model="gemini-3-pro-image")
        self.assertEqual(native, apply_to(native))

    def test_the_script_uses_it(self):
        from scripts import regenerate_hero

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config" / "providers.yaml").write_text(yaml.safe_dump(
                {"llm": {"mode": "anthropic", "api_key": "x", "model": "m"},
                 "image": SECRET_IMAGE}))
            with patch.object(regenerate_hero, "project_root", Path(tmp)):
                self.assertEqual(MODEL, regenerate_hero.load_image_config().model)


class WorkflowPinTest(unittest.TestCase):
    """Run the workflow's real step. Nothing about the daily run may change."""

    def pin(self, **variables):
        workflow = yaml.safe_load((ROOT / ".github/workflows/daily-pipeline.yml").read_text())
        [job] = [j for j in workflow["jobs"].values()
                 if any(s.get("name") == "Pin the hero image model" for s in j["steps"])]
        [step] = [s for s in job["steps"] if s.get("name") == "Pin the hero image model"]
        # What GitHub puts in the environment: `vars.X || 'default'`.
        env = {"PATH": os.environ["PATH"]}
        for name in ("PIPELINE_IMAGE_MODEL_PIN", "PIPELINE_IMAGE_DISPLAY_NAME"):
            expression = str(job["env"].get(name, workflow.get("env", {}).get(name, "")))
            default = expression.split("'")[1] if "'" in expression else ""
            env[name] = variables.get(name) or default
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            config.mkdir()
            (config / "hero_image.yaml").write_text(SETTINGS_PATH.read_text())
            (config / "providers.yaml").write_text(yaml.safe_dump({"image": SECRET_IMAGE}))
            (Path(tmp) / "bin").mkdir()
            (Path(tmp) / "bin" / "python3").symlink_to(sys.executable)
            env["PATH"] = f"{tmp}/bin:{env['PATH']}"
            env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if "site-packages" in p)
            subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], cwd=tmp, env=env,
                           check=True, capture_output=True, text=True)
            return yaml.safe_load((config / "providers.yaml").read_text())["image"]

    def test_the_daily_run_uses_the_same_model_as_before(self):
        self.assertEqual({**SECRET_IMAGE, "model": MODEL, "display_name": "Nano Banana 3"},
                         self.pin())

    def test_the_repository_variables_still_override_the_pin(self):
        image = self.pin(PIPELINE_IMAGE_MODEL_PIN="google/gemini-3-pro-image",
                         PIPELINE_IMAGE_DISPLAY_NAME="Gemini 3 Pro Image")
        self.assertEqual(("google/gemini-3-pro-image", "Gemini 3 Pro Image"),
                         (image["model"], image["display_name"]))

    def test_off_still_disables_the_pin(self):
        self.assertEqual(SECRET_IMAGE, self.pin(PIPELINE_IMAGE_MODEL_PIN="off"))

    def test_the_workflow_has_no_copy_of_the_model(self):
        text = (ROOT / ".github/workflows/daily-pipeline.yml").read_text()
        code = [line for line in text.splitlines() if not line.strip().startswith("#")]
        self.assertNotIn(MODEL, "\n".join(code))


if __name__ == "__main__":
    unittest.main()
