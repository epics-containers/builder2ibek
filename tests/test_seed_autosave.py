import os
import subprocess
from pathlib import Path

import pytest

from builder2ibek import seed_autosave as sa

OLD = "BL05I-EA-IOC-03"

SAVE_0 = """\
# autosave R5.3\tAutomatically generated - DO NOT MODIFY
BL05I-EA-ADAM-01:POS.VAL 1.5
<END>
"""

SAVE_1 = """\
# autosave R5.3\tAutomatically generated - DO NOT MODIFY
BL05I-EA-ADAM-01:GAIN 3
BL05I-CG-GAS-01:NAME argon gas
BL05I-CG-GAS-01:WAVE @array@ { "1" "2" }
BL05I-EA-EU2K-01:SP 25
BL05I-EA-ADAM-01:GONE 7
<END>
"""


def _write_saves(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / f"{OLD}_0.sav").write_text(SAVE_0)
    (folder / f"{OLD}_1.sav").write_text(SAVE_1)
    return folder


def test_find_autosave_dir(tmp_path: Path):
    src = _write_saves(tmp_path / "i05/epics/autosave" / OLD)
    assert sa.find_autosave_dir(OLD, tmp_path) == src


def test_find_autosave_dir_none(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match=f"autosave/{OLD}/{OLD}_0.sav"):
        sa.find_autosave_dir(OLD, tmp_path)


def test_find_autosave_dir_takes_newest(tmp_path: Path):
    stale = _write_saves(tmp_path / "i05/epics/autosave" / OLD)
    live = _write_saves(tmp_path / "i05-1/epics/autosave" / OLD)
    os.utime(stale / f"{OLD}_0.sav", (1, 1))
    assert sa.find_autosave_dir(OLD, tmp_path) == live


@pytest.mark.parametrize(
    "target, namespace",
    [("i05-beamline", "i05-beamline"), ("i05-beamline/i05", "i05-beamline")],
)
def test_default_namespace(monkeypatch, target, namespace):
    monkeypatch.setenv("EC_TARGET", target)
    assert sa.default_namespace() == namespace


def test_default_namespace_unset(monkeypatch):
    monkeypatch.delenv("EC_TARGET", raising=False)
    assert sa.default_namespace() is None


def test_snapshot_retries_until_end(tmp_path: Path, monkeypatch):
    src = _write_saves(tmp_path / "src")
    (src / f"{OLD}_1.sav").write_text(SAVE_1.replace("<END>\n", ""))
    dest = tmp_path / "snap"
    dest.mkdir()

    sleeps: list[float] = []

    def finish_writing(seconds: float):
        sleeps.append(seconds)
        (src / f"{OLD}_1.sav").write_text(SAVE_1)

    monkeypatch.setattr(sa.time, "sleep", finish_writing)
    sa.snapshot(src, OLD, dest)
    assert len(sleeps) == 1
    assert (dest / f"{OLD}_1.sav").read_text() == SAVE_1


def test_snapshot_gives_up(tmp_path: Path, monkeypatch):
    src = _write_saves(tmp_path / "src")
    (src / f"{OLD}_0.sav").write_text("")
    dest = tmp_path / "snap"
    dest.mkdir()
    monkeypatch.setattr(sa.time, "sleep", lambda _: None)
    with pytest.raises(ValueError, match=f"{OLD}_0.sav"):
        sa.snapshot(src, OLD, dest, tries=3)


class FakeRun:
    """Records each subprocess.run call and answers with canned stdout."""

    def __init__(self, answer=lambda cmd: ""):
        self.calls: list[list[str]] = []
        self.answer = answer

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=self.answer(cmd))


def test_seed_autosave_kubectl_calls(tmp_path: Path, monkeypatch):
    src = _write_saves(tmp_path / "src")
    pods = "pod/bl05i-ea-adam-01-0\npod/i05-epics-pvcs-7f9c\n"
    run = FakeRun(lambda cmd: pods if "get" in cmd else "")
    monkeypatch.setattr(sa.subprocess, "run", run)

    sa.seed_autosave(OLD, ["bl05i-ea-adam-01"], "i05-beamline", autosave_dir=src)

    calls = [c[3:] for c in run.calls]
    assert all(c[:3] == ["kubectl", "-n", "i05-beamline"] for c in run.calls)
    dest = "/mounts/autosave/bl05i-ea-adam-01"
    pod = "i05-epics-pvcs-7f9c"
    assert calls[0] == ["get", "pods", "-o", "name"]
    assert calls[1] == ["exec", pod, "--", "mkdir", "-p", dest]
    copied = [c[2] for c in calls if c[0] == "cp"]
    assert copied == [
        f"{pod}:{dest}/autosave_positions.sav",
        f"{pod}:{dest}/autosave_settings.sav",
    ]
    assert calls[-2] == ["exec", pod, "--", "chmod", "-R", "a+rwX", dest]
    assert calls[-1] == ["exec", pod, "--", "ls", "-l", dest]


def test_seed_autosave_no_pvcs_pod(tmp_path: Path, monkeypatch):
    src = _write_saves(tmp_path / "src")
    monkeypatch.setattr(sa.subprocess, "run", FakeRun(lambda cmd: "pod/other-0\n"))
    with pytest.raises(ValueError, match="no \\*-epics-pvcs pod"):
        sa.seed_autosave(OLD, ["bl05i-ea-adam-01"], "ns", autosave_dir=src)


def test_seed_autosave_dry_run(tmp_path: Path, monkeypatch, capsys):
    src = _write_saves(tmp_path / "src")
    run = FakeRun()
    monkeypatch.setattr(sa.subprocess, "run", run)
    sa.seed_autosave(OLD, ["bl05i-ea-adam-01"], None, autosave_dir=src, dry_run=True)
    assert run.calls == []
    assert "would copy autosave_settings.sav" in capsys.readouterr().out


def test_seed_autosave_needs_namespace(tmp_path: Path):
    with pytest.raises(ValueError, match="EC_TARGET"):
        sa.seed_autosave(OLD, ["x"], None, autosave_dir=tmp_path)


IOC_YAML = """\
ioc_name: "{{  _global.get_env('IOC_NAME') }}"
entities:
  - type: epics.EpicsEnvSet
    name: LOCATION
    value: BL05I-NT-RACK-02, I05 CIA2
  - type: autosave.Autosave
    P: 'BL05I-EA-ADAM-01:'
  - type: adam.thing
    P: BL05I-CG-GAS-01
    DESC: not a prefix
"""


def test_check_autosave(tmp_path: Path, monkeypatch, capsys):
    src = _write_saves(tmp_path / "src")
    ioc_yaml = tmp_path / "services/bl05i-ea-adam-01/config/ioc.yaml"
    ioc_yaml.parent.mkdir(parents=True)
    ioc_yaml.write_text(IOC_YAML)

    def caget(cmd):
        if "-t" in cmd:
            return "Ok\n"
        live = {
            "BL05I-EA-ADAM-01:POS.VAL": "1.5000001",
            "BL05I-EA-ADAM-01:GAIN": "4",
            "BL05I-CG-GAS-01:NAME": "3 a r g",
        }
        # like R7 caget: one PV that does not connect empties the whole output
        if any(pv not in live for pv in cmd[6:]):
            return ""
        return "".join(f"{pv}   {live[pv]}\n" for pv in cmd[6:])

    run = FakeRun(caget)
    monkeypatch.setattr(sa.subprocess, "run", run)
    sa.check_autosave(OLD, ["bl05i-ea-adam-01"], tmp_path, autosave_dir=src)

    assert run.calls[0] == [
        "caget",
        "-t",
        "-w",
        "2",
        "BL05I-EA-ADAM-01:SR_rebootStatusStr",
    ]
    # EU2K is not one of the IOC's prefixes, the @array@ line is skipped
    assert run.calls[1][:6] == ["caget", "-n", "-g", "15", "-w", "2"]
    # then one at a time, after the batch printed nothing
    singles = run.calls[2:]
    assert all(c == ["caget", "-n", "-g", "15", "-w", "1", c[6]] for c in singles)
    assert sorted(c[6] for c in singles) == sorted(run.calls[1][6:])
    assert sorted(run.calls[1][6:]) == [
        "BL05I-CG-GAS-01:NAME",
        "BL05I-EA-ADAM-01:GAIN",
        "BL05I-EA-ADAM-01:GONE",
        "BL05I-EA-ADAM-01:POS.VAL",
    ]
    out = capsys.readouterr().out
    assert "reboot status: Ok" in out
    assert "differs  BL05I-EA-ADAM-01:GAIN" in out
    assert "2 compared, 1 differ, 1 not connected, 1 arrays skipped" in out


def test_caget_rereads_only_missing(monkeypatch):
    def caget(cmd):
        return "PV:A 1\n" if cmd[6:] in (["PV:A", "PV:B"], ["PV:A"]) else ""

    run = FakeRun(caget)
    monkeypatch.setattr(sa.subprocess, "run", run)
    assert sa.caget_values(["PV:A", "PV:B"]) == {"PV:A": "1"}
    assert run.calls[1:] == [["caget", "-n", "-g", "15", "-w", "1", "PV:B"]]


def test_check_ioc_down(tmp_path: Path, monkeypatch, capsys):
    ioc_yaml = tmp_path / "ioc.yaml"
    ioc_yaml.write_text(IOC_YAML)
    run = FakeRun()
    monkeypatch.setattr(sa.subprocess, "run", run)
    sa.check_ioc("bl05i-ea-adam-01", ioc_yaml, {"BL05I-EA-ADAM-01:GAIN": "3"})
    assert len(run.calls) == 1
    assert "is bl05i-ea-adam-01 running?" in capsys.readouterr().out


def test_check_ioc_empty_status_is_up(tmp_path: Path, monkeypatch, capsys):
    # caget -t prints a bare newline for a connected empty string
    ioc_yaml = tmp_path / "ioc.yaml"
    ioc_yaml.write_text(IOC_YAML)
    run = FakeRun(lambda cmd: "\n" if "-t" in cmd else "")
    monkeypatch.setattr(sa.subprocess, "run", run)
    sa.check_ioc("bl05i-ea-adam-01", ioc_yaml, {"BL05I-EA-ADAM-01:GAIN": "3"})
    out = capsys.readouterr().out
    assert "running?" not in out
    assert "reboot status:" in out
    assert len(run.calls) > 1


def test_caget_keeps_output_on_timeout(monkeypatch):
    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 30, output=b"PV:A 1\n")

    monkeypatch.setattr(sa.subprocess, "run", hang)
    assert sa.caget_values(["PV:A"]) == {"PV:A": "1"}


@pytest.mark.parametrize(
    "saved, live, equal",
    [
        ("1", "1", True),
        ("0.1", "0.1000000001", True),
        ("2.5499", "2.54965", False),
        ("0", "1e-13", True),
        ("abc", "abd", False),
    ],
)
def test_same(saved, live, equal):
    assert sa.same(saved, live) is equal
