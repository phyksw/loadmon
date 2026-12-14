import os
from pathlib import Path

import yaml


def sensor_file():
    return Path(os.environ.get("LENSRESTORE_SENSOR") or Path(__file__).resolve().parents[2] / "configs" / "sensors" / "example.yaml")


_S = yaml.safe_load(sensor_file().read_text(encoding="utf-8"))
PITCH_UM = float(_S["pixel_pitch_um"])
SIZE_PX = (int(_S["width_px"]), int(_S["height_px"]))
