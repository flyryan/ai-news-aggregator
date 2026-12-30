"""The hero image settings shared by the workflow, the host and the scripts."""

from pathlib import Path

import yaml

from agents.config import ImageProviderConfig, load_yaml_with_env

SETTINGS_PATH = Path(__file__).resolve().parents[1] / "config" / "hero_image.yaml"


def load_hero_config(path: Path = SETTINGS_PATH) -> ImageProviderConfig:
    """The tracked settings with the key from the environment.

    Raises EnvVarError when the key is not set. There is no second provider to
    fall back to: a draft made with another model than production's would
    mislead whoever reviews it.
    """
    return ImageProviderConfig(**load_yaml_with_env(path))


def apply_to(image: ImageProviderConfig, path: Path = SETTINGS_PATH) -> ImageProviderConfig:
    """`image` with the tracked model, if both use the same kind of provider.

    A checkout configured for another provider keeps its own model, because
    model names do not carry over between providers.
    """
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    if image.mode != settings["mode"]:
        return image
    return image.model_copy(
        update={"model": settings["model"], "display_name": settings["display_name"]}
    )
