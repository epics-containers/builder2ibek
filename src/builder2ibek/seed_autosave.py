"""
Seed the autosave of new ibek IOCs from the dev-c7 IOC they replace, and check
that the new IOCs restored it.

``seed_autosave`` snapshots the old IOC's ``<OLD>_N.sav`` files from its
``/dls_sw/<domain>/epics/autosave/<OLD>`` folder, converts them with
``migrate_folder`` and copies the result into each new IOC's folder on the
autosave PVC, through the ``<domain>-epics-pvcs`` pod of the namespace.

``check_autosave`` compares every value the old IOC saved under the PV
prefixes a new IOC serves with the live PV, read with caget.
"""

import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import repeat
from pathlib import Path

from ruamel.yaml import YAML

from builder2ibek.devc7 import DLS_SW
from builder2ibek.migrate_autosave import _is_data, find_legacy_set, migrate_folder

AUTOSAVE_MOUNT = "/mounts/autosave"
END = "<END>"

# a DLS device name at the start of a value, e.g. BL05I-MO-STEP-01 in
# "BL05I-MO-STEP-01:" or BL05I-DI-PHDGN-10 in "BL05I-DI-PHDGN-10:DCAM"
_DEVICE_RE = re.compile(r"^[A-Z0-9]+-[A-Z0-9]+-[A-Z0-9]+-\d+")
# caget prints an array as "<count> <element> <element> ..."
_ARRAY_RE = re.compile(r"^\d+ \S+ \S")
CAGET_CHUNK = 200
CAGET_TIMEOUT = 30
CAGET_WORKERS = 20


def find_autosave_dir(old: str, dls_sw: Path = DLS_SW) -> Path:
    """
    The ``<dls_sw>/*/epics/autosave/<old>`` folder holding ``<old>_0.sav``;
    of several (a stale copy under another domain), the most recently saved.
    """
    found = sorted(
        dls_sw.glob(f"*/epics/autosave/{old}/{old}_0.sav"),
        key=lambda p: p.stat().st_mtime,
    )
    if not found:
        raise FileNotFoundError(f"no {dls_sw}/*/epics/autosave/{old}/{old}_0.sav")
    if len(found) > 1:
        others = ", ".join(str(p.parent) for p in found[:-1])
        print(f"{old} also has older autosave folders, not used: {others}")
    return found[-1].parent


def default_namespace() -> str | None:
    """The namespace in ``EC_TARGET``: ``<namespace>`` or ``<namespace>/<app>``."""
    target = os.environ.get("EC_TARGET")
    return target.split("/")[0] if target else None


def _complete(path: Path) -> bool:
    lines = path.read_text(encoding="latin-1").splitlines()
    return bool(lines) and lines[-1].startswith(END)


def snapshot(
    src: Path, old: str, dest: Path, tries: int = 5, wait: float = 5.0
) -> None:
    """
    Copy ``<old>_N.sav`` from ``src`` to ``dest``, retrying while a copy lacks
    its trailing ``<END>`` line: the old IOC may be writing it.
    """
    for attempt in range(1, tries + 1):
        bad = []
        for path in find_legacy_set(src, old).values():
            copy = dest / path.name
            copy.write_bytes(path.read_bytes())
            if not _complete(copy):
                bad.append(path.name)
        if not bad:
            return
        if attempt < tries:
            time.sleep(wait)
    raise ValueError(f"incomplete save file(s) after {tries} tries: {', '.join(bad)}")


def _kubectl(namespace: str, *args: str) -> str:
    return subprocess.run(
        ["kubectl", "-n", namespace, *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    ).stdout


def find_pvcs_pod(namespace: str) -> str:
    """The ``*-epics-pvcs`` pod of ``namespace``, which mounts the autosave PVC."""
    for name in _kubectl(namespace, "get", "pods", "-o", "name").split():
        pod = name.removeprefix("pod/")
        if "-epics-pvcs-" in pod:
            return pod
    raise ValueError(f"no *-epics-pvcs pod in namespace {namespace}")


def copy_to_pod(namespace: str, pod: str, files: list[Path], ioc: str) -> None:
    """Copy ``files`` into ``ioc``'s autosave folder through the pvcs pod."""
    dest = f"{AUTOSAVE_MOUNT}/{ioc}"
    # the folder only appears when the IOC first mounts it
    _kubectl(namespace, "exec", pod, "--", "mkdir", "-p", dest)
    for f in files:
        _kubectl(namespace, "cp", str(f), f"{pod}:{dest}/{f.name}")
    # the pod writes as root; autosave in a non-root IOC must rewrite the files
    _kubectl(namespace, "exec", pod, "--", "chmod", "-R", "a+rwX", dest)
    print(_kubectl(namespace, "exec", pod, "--", "ls", "-l", dest), end="")


def seed_autosave(
    old: str,
    new_iocs: list[str],
    namespace: str | None,
    autosave_dir: Path | None = None,
    dry_run: bool = False,
    dls_sw: Path = DLS_SW,
) -> None:
    """Seed each of ``new_iocs`` with the converted saves of ``old``."""
    if not dry_run and not namespace:
        raise ValueError("no namespace: pass --namespace or set EC_TARGET")
    src = autosave_dir or find_autosave_dir(old, dls_sw)
    print(f"old saves: {src}")
    with tempfile.TemporaryDirectory() as tmp:
        snap, out = Path(tmp) / "snapshot", Path(tmp) / "out"
        snap.mkdir()
        out.mkdir()
        snapshot(src, old, snap)
        migrate_folder(snap, out, stem=old)
        files = sorted(out.glob("*.sav"))
        print()
        if dry_run:
            where = f"{namespace or '<namespace>'}/<pvcs pod>"
            for ioc in new_iocs:
                for f in files:
                    print(
                        f"(dry-run: would copy {f.name} to "
                        f"{where}:{AUTOSAVE_MOUNT}/{ioc}/)"
                    )
            return
        assert namespace
        pod = find_pvcs_pod(namespace)
        print(f"using {namespace}/{pod}")
        for ioc in new_iocs:
            copy_to_pod(namespace, pod, files, ioc)
    print(f"\nDone. Now stop the old IOC: ec stop {old.lower()}")
    print("then deploy the new ones:")
    for ioc in new_iocs:
        print(f"  ec deploy -y {ioc} <version>")


def same(saved: str, live: str) -> bool:
    """Equal as text, or as numbers to about 6 significant figures."""
    if saved == live:
        return True
    try:
        a, b = float(saved), float(live)
    except ValueError:
        return False
    scale = abs(a) if abs(a) >= 1e-12 else 1.0
    return abs(a - b) / scale < 1e-6


def read_ioc_yaml(ioc_yaml: Path) -> tuple[str | None, list[str]]:
    """
    The autosave ``P`` of an ioc.yaml and the device prefixes its entities
    name: every string parameter that starts with a DLS device name.
    """
    data = YAML(typ="safe").load(ioc_yaml.read_text()) or {}
    autosave_p = None
    prefixes: set[str] = set()
    for entity in data.get("entities") or []:
        if entity.get("type") == "autosave.Autosave":
            autosave_p = entity.get("P")
        for value in entity.values():
            if isinstance(value, str) and (match := _DEVICE_RE.match(value)):
                prefixes.add(match.group(0))
    return autosave_p, sorted(prefixes)


def saved_values(src: Path, old: str) -> dict[str, str]:
    """Every scalar ``PV value`` of the old IOC's current save set."""
    values: dict[str, str] = {}
    for path in find_legacy_set(src, old).values():
        for line in path.read_text(encoding="latin-1").splitlines():
            if not _is_data(line) or "@array@" in line:
                continue
            pv, _, value = line.partition(" ")
            values[pv] = value.strip()
    return values


def _caget(*args: str) -> str:
    # caget can print every value and then hang on exit (seen through the CA
    # gateway): cap each call and keep what it printed before the kill
    try:
        return subprocess.run(
            ["caget", *args],
            capture_output=True,
            text=True,
            timeout=CAGET_TIMEOUT,
        ).stdout
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        return out.decode() if isinstance(out, bytes) else out


def _caget_values(pvs: list[str], wait: str) -> dict[str, str]:
    # -g 15: caget's default %g prints 6 digits, too few to compare
    live: dict[str, str] = {}
    for line in _caget("-n", "-g", "15", "-w", wait, *pvs).splitlines():
        pv, _, value = line.partition(" ")
        if pv and "***" not in value:
            live[pv] = value.strip()
    return live


def caget_values(pvs: list[str]) -> dict[str, str]:
    """Live values of the connected ``pvs``."""
    live: dict[str, str] = {}
    for i in range(0, len(pvs), CAGET_CHUNK):
        live |= _caget_values(pvs[i : i + CAGET_CHUNK], "2")
    # caget prints nothing for a whole call when one PV does not connect:
    # read the rest one at a time; a PV that still prints nothing is dead
    missing = [[pv] for pv in pvs if pv not in live]
    with ThreadPoolExecutor(max_workers=CAGET_WORKERS) as pool:
        for values in pool.map(_caget_values, missing, repeat("1")):
            live |= values
    return live


def check_ioc(ioc: str, ioc_yaml: Path, saved: dict[str, str]) -> None:
    autosave_p, prefixes = read_ioc_yaml(ioc_yaml)
    print(f"=== {ioc} ({' '.join(prefixes)})")
    if autosave_p:
        out = _caget("-t", "-w", "2", f"{autosave_p}SR_rebootStatusStr")
        if not out:  # caget prints a line even for an empty string value
            print(f"  {autosave_p}SR_rebootStatusStr not connected: is {ioc} running?")
            return
        print(f"  reboot status: {out.strip()}")
    else:
        print("  no autosave.Autosave entity")
    pvs = [pv for pv in saved if pv.startswith(tuple(prefixes))] if prefixes else []
    live = caget_values(pvs)
    compared = differ = dead = arrays = 0
    for pv in pvs:
        if pv not in live:
            dead += 1
        elif _ARRAY_RE.match(live[pv]):
            arrays += 1
        else:
            compared += 1
            if not same(saved[pv], live[pv]):
                differ += 1
                print(f"  differs  {pv:55} saved={saved[pv]} live={live[pv]}")
    print(
        f"  {compared} compared, {differ} differ, {dead} not connected, "
        f"{arrays} arrays skipped"
    )


def check_autosave(
    old: str,
    new_iocs: list[str],
    services_repo: Path,
    autosave_dir: Path | None = None,
    dls_sw: Path = DLS_SW,
) -> None:
    """Compare the old IOC's saved values with the new IOCs' live PVs."""
    src = autosave_dir or find_autosave_dir(old, dls_sw)
    saved = saved_values(src, old)
    for ioc in new_iocs:
        check_ioc(ioc, services_repo / "services" / ioc / "config/ioc.yaml", saved)
