# -*- coding: utf-8 -*-
"""The input templates (templates/my_job) must stay usable: the job file is accepted as it is and with every optional line switched on
the way its header says (remove '# '), the sensor file is the shipped example sensor with another name, the refractive-index table reads,
and the two reference files are read while they are blank (the user writes the design program's values into them) and checked once filled.
No ray tracing, no graphics card, no design file is read."""
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lensrestore import pipeline as P  # noqa: E402
from lensrestore.design import materials as M  # noqa: E402
from lensrestore.design.check import load_reference  # noqa: E402
from lensrestore.design.model import DesignError  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "templates" / "my_job"
OPTIONAL = ("spec", "fno_working", "field_r", "cra_deg_by_field", "efl_mm", "materials", "charts", "position_limit_px",
            "brightness_limit_pct", "gpu_fraction", "reference")
ENV = ("LENSRESTORE_SENSOR", "PIPE_THREADS", "LENSRESTORE_STAGE_SECONDS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "PIPE_GPU_FRACTION")


def job_copy(tmp_path):
    """the template folder as a user would fill it: two design files under the names the template expects (not read here)"""
    d = tmp_path / "pair_01"
    shutil.copytree(TPL, d)
    (d / "designs" / "target.zmx").write_text("design file of the target lens\n", encoding="utf-8")
    (d / "designs" / "slim.seq").write_text("design file of the slim lens\n", encoding="utf-8")
    return d


def switch_on(text):
    """every optional line ('# key: ...' with a known key, at any depth) without its '# ' and with its indentation kept"""
    pat = re.compile(r"^(\s*)# (\s*)(%s):" % "|".join(OPTIONAL))
    return "\n".join(pat.sub(r"\1\2\3:", line) for line in text.splitlines()) + "\n"


def test_the_job_template_is_accepted_as_it_is(tmp_path, monkeypatch):
    for k in ENV:
        monkeypatch.setenv(k, "x")                              # recorded, so that what activate() sets is undone after the test
        monkeypatch.delenv(k)
    d = job_copy(tmp_path)
    job = P.Job(d / "job.yaml")
    assert job.work == (d / "work").resolve()
    assert job.lenses["target"]["design"] == (d / "designs" / "target.zmx").resolve()
    assert job.lenses["slim"]["design"] == (d / "designs" / "slim.seq").resolve()
    assert job.lenses["target"]["spec"] == {} and job.lenses["slim"]["materials"] == []
    for role in ("target", "slim"):                              # the design program's values: the file beside the job file
        assert job.lenses[role]["reference"] is None and job.reference_file(role) == d / "reference" / (role + ".yaml")
    assert job.spec["mtf_lp_mm"] == 60.0 and job.spec["pass_ratio"] == 0.90 and job.restore["side_lobe_clamp"] is True
    assert job.charts == list(P.CHARTS)
    job.activate()                                               # the sensor file passes: its keys and 4000 x 3000
    assert job.work.is_dir()


def test_every_optional_line_of_the_job_template_works_when_switched_on(tmp_path):
    d = job_copy(tmp_path)
    f = d / "job.yaml"
    text = f.read_text(encoding="utf-8")
    on = switch_on(text)
    assert on != text
    f.write_text(on, encoding="utf-8")
    job = P.Job(f)
    for role in ("target", "slim"):
        assert job.lenses[role]["spec"] == {}                    # switched on but left blank: computed from the design file
        assert job.lenses[role]["reference"] == (d / "reference" / (role + ".yaml")).resolve() == job.reference_file(role)
        assert job.lenses[role]["materials"] == [str((d / "materials" / "index_table.csv").resolve())]
    assert job.charts == list(P.CHARTS)
    assert job.spec["position_limit_px"] == 0.5 and job.spec["brightness_limit_pct"] == 1.0
    assert job.compute["gpu_fraction"] == 0.5
    # filled in (these numbers only exercise the checks; they belong to no lens)
    vals = {"fno_working": "2.5", "field_r": "[0.0, 0.5, 1.0]", "cra_deg_by_field": "[0.0, 20.0, 25.0]", "efl_mm": "4.0"}
    filled = on
    for k, v in vals.items():
        filled, n = re.subn(r"(?m)^(\s+%s:)" % k, lambda m, v=v: m.group(1) + " " + v, filled)
        assert n == 2, k                                         # once for each lens
    f.write_text(filled, encoding="utf-8")
    job = P.Job(f)
    for role in ("target", "slim"):
        s = job.lenses[role]["spec"]
        assert set(s) == set(vals) and s["field_r"] == [0.0, 0.5, 1.0] and s["fno_working"] == 2.5
    f.write_text(filled.replace("[0.0, 20.0, 25.0]", "[0.0, 20.0]", 1), encoding="utf-8")
    with pytest.raises(SystemExit):                              # a chief-ray table of the wrong length is refused
        P.Job(f)


def test_the_sensor_template_is_the_example_sensor_with_another_name():
    tpl = yaml.safe_load((TPL / "sensor.yaml").read_text(encoding="utf-8"))
    ex = yaml.safe_load((ROOT / "lensrestore" / "configs" / "sensors" / "example.yaml").read_text(encoding="utf-8"))
    assert tpl.pop("name") != ex.pop("name")
    assert tpl == ex
    assert (tpl["width_px"], tpl["height_px"]) == P.PIXELS


def test_the_index_table_template_reads():
    rows = M.read_index_csv(TPL / "materials" / "index_table.csv")
    assert sorted(rows) == ["PLASTIC_A", "PLASTIC_B"]
    for wl, n in rows.values():
        assert len(wl) >= 3 and wl == sorted(wl) and wl[0] <= 0.44         # covers short design wavelengths such as 0.47 um
        assert n == sorted(n, reverse=True)                      # normal dispersion: the index falls with the wavelength
    lib = M.GlassLibrary()
    assert sorted(lib.add_csv(TPL / "materials" / "index_table.csv")) == ["PLASTIC_A", "PLASTIC_B"]


def test_the_blank_reference_templates_are_read():
    for ref in ("target.yaml", "slim.yaml"):
        doc = load_reference(TPL / "reference" / ref)
        assert set(doc) == {"program", "distortion_reference", "fields"}, ref        # every value is empty = not given
        assert [e["rel"] for e in doc["fields"]] == [0.3, 0.5, 0.7, 0.9, 1.0]
        assert all(set(e) <= {"rel", "mtf"} and not e.get("mtf") for e in doc["fields"])


def test_a_filled_reference_template_is_checked(tmp_path):
    """the values go into the empty places; a value written with its unit is refused with a message"""
    src = (TPL / "reference" / "target.yaml").read_text(encoding="utf-8")
    good = re.sub(r"(?m)^efl_mm:", "efl_mm: 4.0", src, count=1)
    good = re.sub(r"(?m)^(      60:)", r"\1 [0.5, 0.6]", good, count=1)
    f = tmp_path / "reference.yaml"
    f.write_text(good, encoding="utf-8")
    doc = load_reference(f)
    assert doc["efl_mm"] == 4.0 and doc["fields"][0]["mtf"] == {60: [0.5, 0.6]}
    f.write_text(re.sub(r"(?m)^efl_mm:", "efl_mm: 4.0 mm", src, count=1), encoding="utf-8")
    with pytest.raises(DesignError):
        load_reference(f)
