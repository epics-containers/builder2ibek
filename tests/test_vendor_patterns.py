"""Adding a converted IOC's runtime patterns to its instance, with ibek mocked.

The published image schemas are mocked too, except for images not in SCHEMAS:
those go to ibek's real fetch, which IBEK_SCHEMA_CACHE (set by conftest) keeps
away from the user's cache.
"""

import io
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from builder2ibek import convert, vendor_patterns
from builder2ibek.patterns import Pattern, PatternPlan
from builder2ibek.vendor_patterns import (
    RUNTIME_IMAGE,
    RUNTIME_TAG_ENV,
    add_patterns,
    runtime_image,
)
from tests.pattern_pins import PATTERN_LIBRARY

RUNTIME = f"{RUNTIME_IMAGE}:2.0ec2"
# stand-in for a generic IOC image whose published schema is mocked
VAC = "ghcr.io/epics-containers/ioc-dlslinuxvac:2026.8.1"
# a registry ibek has no published schema for: fails without the network
GITLAB = "gitlab.diamond.ac.uk:5050/controls/containers/ioc-vac:1.0"
SAMPLE = Path(__file__).parent / "samples" / "BL99P-EA-IOC-05.xml"
LOCK = """\
version: 1
patterns:
  attocubeInterf:
    version: 0.1.0
    source: github.com/epics-containers/ibek-runtime-streamdevice
    files: {}
"""


def _pattern(module: str, model: str) -> Pattern:
    return Pattern(
        library="ibek-runtime-streamdevice",
        module=module,
        version="0.8.1",
        models=frozenset({model}),
        support_yaml=Path("unused"),
    )


ATTO = _pattern("attocubeInterf", "ids3010")
SCROLL = _pattern("EdwardsScroll", "EdwardsScroll")
ENTITIES = [
    {"type": "asyn.AsynIP", "name": "p", "port": "localhost:1"},
    {"type": "attocubeInterf.ids3010", "P": "X", "PORT": "p", "Q": "01"},
    {"type": "EdwardsScroll.EdwardsScroll", "P": "Y", "port": "p"},
]
SCHEMAS = {
    RUNTIME: frozenset({"asyn.AsynIP", "epics.EpicsEnvSet"}),
    VAC: frozenset({"asyn.AsynIP", "rgamv2.rgamv2", "EdwardsScroll.EdwardsScroll"}),
}


def _schema(types: frozenset[str]) -> dict:
    mapping = {t: f"#/$defs/{t}" for t in types}
    items = {"discriminator": {"mapping": mapping}}
    return {"properties": {"entities": {"items": items}}}


class FakeIndex:
    failures: dict[str, str] = {}
    unindexed: dict[str, str] = {}

    def plan(self, entities):
        return PatternPlan(patterns=[ATTO, SCROLL])


@pytest.fixture
def ibek(monkeypatch) -> Iterator[list[tuple[str, ...]]]:
    """Mock the index, the image schemas and ibek; return ibek's calls."""
    calls: list[tuple[str, ...]] = []

    def run(*args: str):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    real_fetch = vendor_patterns._fetch_base_schema

    def fetch(image: str) -> dict:
        if image in SCHEMAS:
            return _schema(SCHEMAS[image])
        return real_fetch(image)

    monkeypatch.setattr(vendor_patterns, "pattern_index", FakeIndex)
    monkeypatch.setattr(vendor_patterns, "_fetch_base_schema", fetch)
    monkeypatch.setattr(vendor_patterns, "runtime_image", lambda: (RUNTIME, ""))
    monkeypatch.setattr(vendor_patterns, "_ibek", run)
    vendor_patterns.image_entity_types.cache_clear()
    yield calls
    vendor_patterns.image_entity_types.cache_clear()


def _instance(root: Path, image: str) -> Path:
    instance = root / "services" / "bl01t-ea-ioc-01"
    (instance / "config").mkdir(parents=True)
    (instance / "values.yaml").write_text(f"ioc-instance:\n  image: {image}\n")
    return instance


def _adds(calls) -> list[str]:
    return [c[2] for c in calls if c[:2] == ("pattern", "add")]


def test_runtime_image_override_release_and_tag(monkeypatch):
    runtime_image.cache_clear()
    monkeypatch.setenv(RUNTIME_TAG_ENV, "2.8.26ec8")
    assert runtime_image() == (f"{RUNTIME_IMAGE}:2.8.26ec8", "")

    # the latest published release of the generic IOC repo, which has no
    # -runtime suffix
    runtime_image.cache_clear()
    monkeypatch.delenv(RUNTIME_TAG_ENV)
    repos = []
    monkeypatch.setattr(
        vendor_patterns, "github_release", lambda repo: repos.append(repo) or "ec9"
    )
    assert runtime_image() == (f"{RUNTIME_IMAGE}:ec9", "")
    assert repos == ["epics-containers/ioc-streamdevice"]

    # else its highest tag, with a warning
    runtime_image.cache_clear()

    def unreachable(repo):
        raise OSError("rate limited")

    monkeypatch.setattr(vendor_patterns, "github_release", unreachable)
    monkeypatch.setattr(vendor_patterns, "latest_tag", lambda url: "ec10")
    image, warning = runtime_image()
    assert image == f"{RUNTIME_IMAGE}:ec10"
    assert "rate limited" in warning and "may not be published" in warning
    runtime_image.cache_clear()


@pytest.mark.parametrize("token", [None, "secret"])
def test_github_release_sends_the_token(monkeypatch, token):
    """$GITHUB_TOKEN authenticates the release lookup, which anonymous
    requests soon exhaust the rate limit of."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    if token:
        monkeypatch.setenv("GITHUB_TOKEN", token)
    else:
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    requests = []

    def urlopen(request, **kwargs):
        requests.append(request)
        return io.BytesIO(b'{"tag_name": "R2-3ec7"}')

    monkeypatch.setattr(vendor_patterns.urllib.request, "urlopen", urlopen)
    assert vendor_patterns.github_release("org/ioc-x") == "R2-3ec7"
    (request,) = requests
    assert request.full_url == "https://api.github.com/repos/org/ioc-x/releases/latest"
    auth = request.get_header("Authorization")
    assert auth == (f"Bearer {token}" if token else None)


@pytest.mark.parametrize("image", ["REPLACE_WITH_IMAGE_URI", f"{RUNTIME_IMAGE}:2.0ec1"])
def test_pattern_only_gets_the_runtime_image(tmp_path: Path, ibek, image: str):
    instance = _instance(tmp_path, image)
    entities = ENTITIES[:2]  # asyn is built by the runtime image

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    assert RUNTIME in (instance / "values.yaml").read_text()
    # every pattern the plan picked, with no --source, vendoring only the
    # models the IOC uses (it has no EdwardsScroll entity: no --model, all files)
    assert ibek == [
        ("pattern", "add", ATTO.ref, str(instance), "--model", "ids3010"),
        ("pattern", "add", SCROLL.ref, str(instance)),
    ]
    assert f"image set to {RUNTIME}" in report.notes
    assert not report.warnings


def test_mixed_skips_patterns_the_image_installs(tmp_path: Path, ibek):
    instance = _instance(tmp_path, VAC)
    entities = [*ENTITIES, {"type": "rgamv2.rgamv2", "name": "m"}]

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    assert VAC in (instance / "values.yaml").read_text()
    assert _adds(ibek) == [ATTO.ref]
    assert f"EdwardsScroll is build-time: {VAC} installs it" in report.notes


BL21I = Pattern(
    library="ibek-runtime-support",
    module="BL21I",
    version="0.4.0",
    models=frozenset({"TTHBumpstripMonitor"}),
    support_yaml=Path("unused"),
)


@pytest.mark.parametrize(
    "failing", ["ibek-runtime-streamdevice", "ibek-runtime-support"]
)
def test_library_failure_warns(tmp_path: Path, ibek, monkeypatch, failing: str):
    """Either library: the other library's patterns are still added."""

    class Index(FakeIndex):
        failures = {failing: "unreachable"}

    monkeypatch.setattr(vendor_patterns, "pattern_index", Index)
    instance = _instance(tmp_path, VAC)
    report = add_patterns(ENTITIES, instance / "config" / "ioc.yaml")
    assert _adds(ibek) == [ATTO.ref]
    assert [w for w in report.warnings if "not added" in w] == [
        f"{failing} patterns not added: unreachable"
    ]


def test_beamline_pattern_is_added_even_when_the_image_has_it(
    tmp_path: Path, ibek, monkeypatch
):
    """Beamline modules are always deployed per instance with ibek pattern add."""
    beamline = {"type": "BL21I.TTHBumpstripMonitor", "P": "A", "R": ":1"}
    monkeypatch.setitem(SCHEMAS, VAC, SCHEMAS[VAC] | {beamline["type"]})

    class Index:
        failures: dict[str, str] = {}
        unindexed: dict[str, str] = {}

        def plan(self, entities):
            return PatternPlan(patterns=[SCROLL, BL21I])

    monkeypatch.setattr(vendor_patterns, "pattern_index", Index)
    instance = _instance(tmp_path, VAC)
    entities = [ENTITIES[0], ENTITIES[2], beamline]

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [BL21I.ref]
    assert f"EdwardsScroll is build-time: {VAC} installs it" in report.notes
    assert not [n for n in report.notes if n.startswith("BL21I is")]


def test_mixed_without_image_schema_adds_all(tmp_path: Path, ibek):
    """ibek's real fetch fails for the image, and the conversion carries on."""
    instance = _instance(tmp_path, GITLAB)
    entities = [*ENTITIES, {"type": "other.thing"}]

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [ATTO.ref, SCROLL.ref]
    assert report.warnings == [
        f"cannot fetch the ioc schema of {GITLAB}; adding every pattern",
        "no support YAML in ibek-support* for other: runtime patterns are "
        "vendored whole, not by model",
        "unresolved module other, nothing can run it: no generic model and no "
        "runtime pattern",
    ]
    assert GITLAB in (instance / "values.yaml").read_text()


def test_unreadable_values_yaml_is_a_warning(tmp_path: Path, ibek):
    instance = _instance(tmp_path, "unused")
    (instance / "values.yaml").write_text("ioc-instance: [unclosed\n")

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert any("cannot read the image" in w for w in report.warnings)
    assert _adds(ibek) == [ATTO.ref, SCROLL.ref]
    assert (instance / "values.yaml").read_text() == "ioc-instance: [unclosed\n"


def test_mixed_with_placeholder_warns(tmp_path: Path, ibek):
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI")
    entities = [*ENTITIES, {"type": "rgamv2.rgamv2", "name": "m"}]

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [ATTO.ref, SCROLL.ref]
    assert "REPLACE_WITH_IMAGE_URI" in (instance / "values.yaml").read_text()
    assert report.warnings == [
        "mixed IOC with no image set: patterns added to the instance; set the "
        "generic IOC image and re-run xml2yaml to drop patterns the image "
        "already installs"
    ]


def test_runtime_schema_unavailable_leaves_the_image(tmp_path: Path, ibek, monkeypatch):
    monkeypatch.setattr(vendor_patterns, "runtime_image", lambda: (GITLAB, ""))
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI")

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert "REPLACE_WITH_IMAGE_URI" in (instance / "values.yaml").read_text()
    assert report.warnings == [
        f"runtime image schema unavailable ({GITLAB}): pattern-only check skipped"
    ]
    assert _adds(ibek) == [ATTO.ref, SCROLL.ref]


def test_no_instance_only_reports(tmp_path: Path, ibek):
    report = add_patterns(ENTITIES[:2], tmp_path / "ioc.yaml")

    assert ibek == []
    assert report.notes == [
        f"would add runtime pattern {ATTO.ref}",
        f"would add runtime pattern {SCROLL.ref}",
        f"image: {RUNTIME}",
        "pattern modules: attocubeInterf",
        "build-time modules: asyn",
    ]


def _lock(select: str, version: str = "0.1.0") -> str:
    """LOCK with a ``select:`` for attocubeInterf, locked at ``version``."""
    return (
        LOCK.replace("version: 1", "version: 4")
        .replace("version: 0.1.0", f"version: {version}")
        .replace("    files: {}", f"    select:\n{select}    files: {{}}")
    )


LATEST = LOCK.replace("0.1.0", ATTO.version)


SELECTED = _lock("      models:\n      - ids3010\n")


def test_locked_pattern_is_left_alone(tmp_path: Path, ibek):
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(SELECTED)

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [SCROLL.ref]
    assert (instance / "runtime-lock.yaml").read_text() == SELECTED
    assert any(
        "attocubeInterf stays at 0.1.0" in n and "not 0.8.1" in n for n in report.notes
    )


@pytest.mark.parametrize(
    "lock",
    [LATEST, _lock("      models:\n      - ids3010\n      - other\n", ATTO.version)],
    ids=["no selection", "other models"],
)
def test_locked_pattern_follows_the_models_in_use(tmp_path: Path, ibek, lock: str):
    """A pattern locked at the latest release whose selected models are not the
    ones the IOC uses is added again, vendoring only those models' files."""
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(lock)

    add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert ibek[0] == ("pattern", "add", ATTO.ref, str(instance), "--model", "ids3010")


def test_older_locked_pattern_keeps_its_selection(tmp_path: Path, ibek):
    """The models in use are worked out from the latest release, so a pattern
    locked at an older one is not added again, whatever it selects."""
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(LOCK)

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [SCROLL.ref]
    assert (instance / "runtime-lock.yaml").read_text() == LOCK
    assert any("attocubeInterf stays at 0.1.0" in n for n in report.notes)


def test_hand_selected_files_are_kept(tmp_path: Path, ibek):
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(
        _lock("      only:\n      - a.db\n", ATTO.version)
    )

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [SCROLL.ref]
    assert "attocubeInterf keeps the file selection runtime-lock.yaml has for it" in (
        report.notes
    )


def test_all_locked_regenerates_the_schema(tmp_path: Path, ibek, monkeypatch):
    monkeypatch.setattr(FakeIndex, "plan", lambda self, e: PatternPlan([ATTO]))
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(SELECTED)

    add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    # the ioc.yaml was rewritten, so ibek sets its schema header again
    assert ibek == [("pattern", "schema", str(instance))]


def test_any_failure_is_a_conversion_warning(tmp_path: Path, monkeypatch):
    """Whatever adding patterns raises, the ioc.yaml is written."""

    def fail(entities, ioc_yaml, image, image_types):
        raise OSError("read-only file system")

    monkeypatch.setattr(convert, "add_patterns", fail)
    ioc_yaml = tmp_path / "ioc.yaml"

    result = convert.convert_file(SAMPLE, ioc_yaml, "schema")

    assert ioc_yaml.is_file()
    assert "runtime patterns not added: read-only file system" in result.warnings


def test_set_image_replaces_only_the_image_line(tmp_path: Path):
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI  # set me")
    values = instance / "values.yaml"
    values.write_text("# was REPLACE_WITH_IMAGE_URI\n" + values.read_text())

    assert vendor_patterns._set_image(instance, RUNTIME)[0]

    assert values.read_text() == (
        f"# was REPLACE_WITH_IMAGE_URI\nioc-instance:\n  image: {RUNTIME}  # set me\n"
    )


def test_set_image_never_downgrades(tmp_path: Path, ibek, monkeypatch):
    newer = f"{RUNTIME_IMAGE}:2.0ec3"
    # the module report reads the kept image's schema: no such tag is published
    monkeypatch.setitem(SCHEMAS, newer, SCHEMAS[RUNTIME])
    instance = _instance(tmp_path, newer)

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    assert newer in (instance / "values.yaml").read_text()
    assert f"values.yaml keeps {newer}, not older {RUNTIME}" in report.notes


def test_modules_are_reported_against_the_image_values_yaml_keeps(
    tmp_path: Path, ibek, monkeypatch
):
    newer = f"{RUNTIME_IMAGE}:2.0ec3"
    monkeypatch.setitem(SCHEMAS, newer, frozenset({"epics.EpicsEnvSet"}))
    instance = _instance(tmp_path, newer)

    report = add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml")

    # the kept image, unlike the latest release, does not build asyn
    assert {s.module: s.kind for s in report.modules}["asyn"] == "unresolved"


def test_only_ioc_yaml_is_an_instance(tmp_path: Path):
    instance = _instance(tmp_path, RUNTIME)
    assert vendor_patterns.instance_folder(instance / "config" / "ioc.yaml")
    assert vendor_patterns.instance_folder(instance / "config" / "x.yaml") is None


def test_image_must_install_every_type_the_ioc_uses(tmp_path: Path, ibek):
    """An image with only some of a module's models does not replace its pattern."""
    instance = _instance(tmp_path, VAC)
    entities = [
        *ENTITIES,
        {"type": "EdwardsScroll.other", "P": "Z"},
        {"type": "rgamv2.rgamv2", "name": "m"},
    ]

    add_patterns(entities, instance / "config" / "ioc.yaml")

    assert _adds(ibek) == [ATTO.ref, SCROLL.ref]


# A mixed IOC: build-time modules, StreamDevice patterns (VAC installs one of
# them, EdwardsScroll) and a module with no generic model or pattern
LEYBOLD = {"type": "LeyboldTurbo.LeyboldPortDriver", "name": "t"}
MIXED = [*ENTITIES, {"type": "rgamv2.rgamv2", "name": "m"}, LEYBOLD]


@pytest.fixture
def generic(monkeypatch):
    """The modules with a generic model, as ibek-support* would give them."""
    modules = frozenset({"asyn", "rgamv2", "EdwardsScroll"})
    monkeypatch.setattr(vendor_patterns, "generic_modules", lambda: modules)


def _kinds(report) -> dict[str, str]:
    return {s.module: s.kind for s in report.modules}


def test_mixed_ioc_module_report_with_image(tmp_path: Path, ibek, generic):
    """Outside a services repo, --image decides which patterns are left out."""
    report = add_patterns(MIXED, tmp_path / "ioc.yaml", image=VAC)

    assert ibek == []
    assert _kinds(report) == {
        "asyn": "build-time",
        "attocubeInterf": "pattern",
        "EdwardsScroll": "build-time",
        "rgamv2": "build-time",
        "LeyboldTurbo": "unresolved",
    }
    assert report.notes == [
        f"would add runtime pattern {ATTO.ref}",
        f"image: {VAC}",
        "pattern modules: attocubeInterf",
        "build-time modules: asyn, EdwardsScroll, rgamv2",
        f"EdwardsScroll is build-time: {VAC} installs it",
    ]
    assert report.warnings == [
        "unresolved module LeyboldTurbo, nothing can run it: "
        f"{VAC} does not build LeyboldTurbo.LeyboldPortDriver"
    ]


def test_mixed_ioc_module_report_without_image(tmp_path: Path, ibek, generic):
    """With no image, the generic models decide build-time or unresolved."""
    report = add_patterns(MIXED, tmp_path / "ioc.yaml")

    assert _kinds(report) == {
        "asyn": "build-time",
        "attocubeInterf": "pattern",
        "EdwardsScroll": "pattern",
        "rgamv2": "build-time",
        "LeyboldTurbo": "unresolved",
    }
    assert report.warnings == [
        "unresolved module LeyboldTurbo, nothing can run it: no generic model "
        "and no runtime pattern"
    ]


def test_pattern_rejected_without_generic_model_is_unresolved(
    tmp_path: Path, ibek, generic, monkeypatch
):
    reason = f"{ATTO.ref} rejects 0.Q: Field required"
    monkeypatch.setattr(
        FakeIndex,
        "plan",
        lambda self, e: PatternPlan([SCROLL], {"attocubeInterf": reason}),
    )
    report = add_patterns(ENTITIES, tmp_path / "ioc.yaml")

    assert _kinds(report)["attocubeInterf"] == "unresolved"
    assert (
        "unresolved module attocubeInterf, nothing can run it: no generic model, "
        f"and {reason}"
    ) in report.warnings


def test_pattern_rejected_with_generic_model_is_build_time(
    tmp_path: Path, ibek, generic, monkeypatch
):
    reason = f"{SCROLL.ref}: pattern not yet aligned with the generic model"
    monkeypatch.setattr(
        FakeIndex,
        "plan",
        lambda self, e: PatternPlan([ATTO], {"EdwardsScroll": reason}),
    )
    report = add_patterns(ENTITIES, tmp_path / "ioc.yaml")

    assert _kinds(report)["EdwardsScroll"] == "build-time"
    assert f"EdwardsScroll is build-time: {reason}" in report.notes


def test_image_option_sets_the_placeholder(tmp_path: Path, ibek, generic):
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI")

    report = add_patterns(MIXED, instance / "config" / "ioc.yaml", image=VAC)

    assert f"image: {VAC}" in (instance / "values.yaml").read_text()
    assert f"image set to {VAC}" in report.notes
    assert _adds(ibek) == [ATTO.ref]
    assert _kinds(report)["EdwardsScroll"] == "build-time"


def test_image_option_on_a_pattern_only_ioc_is_kept(tmp_path: Path, ibek):
    """A given image is planned against, never swapped for the runtime image."""
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI")

    add_patterns(ENTITIES[:2], instance / "config" / "ioc.yaml", image=VAC)

    assert f"image: {VAC}" in (instance / "values.yaml").read_text()
    assert _adds(ibek) == [ATTO.ref]


def test_image_option_never_replaces_a_set_image(tmp_path: Path, ibek, generic):
    instance = _instance(tmp_path, RUNTIME)

    report = add_patterns(MIXED, instance / "config" / "ioc.yaml", image=VAC)

    assert f"image: {RUNTIME}" in (instance / "values.yaml").read_text()
    assert (
        f"values.yaml names {RUNTIME}, not {VAC}: planned against {VAC}; set it "
        "in values.yaml"
    ) in report.warnings
    # planned against VAC, which installs EdwardsScroll
    assert _adds(ibek) == [ATTO.ref]


def test_no_patterns_still_reports_modules(tmp_path: Path, ibek, generic, monkeypatch):
    monkeypatch.setattr(FakeIndex, "plan", lambda self, e: PatternPlan())
    instance = _instance(tmp_path, "REPLACE_WITH_IMAGE_URI")

    report = add_patterns(
        [ENTITIES[0], LEYBOLD], instance / "config" / "ioc.yaml", image=VAC
    )

    assert ibek == []
    assert f"image: {VAC}" in (instance / "values.yaml").read_text()
    assert _kinds(report) == {"asyn": "build-time", "LeyboldTurbo": "unresolved"}


def test_xml2yaml_prints_the_module_report(tmp_path: Path, ibek, monkeypatch):
    from typer.testing import CliRunner

    from builder2ibek.__main__ import cli

    seen = []

    def fake(entities, ioc_yaml, image, image_types):
        seen.append(image)
        return vendor_patterns.PatternReport(
            notes=["pattern modules: x"], warnings=["unresolved module y, ..."]
        )

    monkeypatch.setattr(convert, "add_patterns", fake)
    result = CliRunner().invoke(
        cli,
        ["xml2yaml", str(SAMPLE), "--yaml", str(tmp_path / "ioc.yaml"), "--image", VAC],
    )

    assert result.exit_code == 0, result.output
    assert seen == [VAC]
    assert "pattern modules: x" in result.output
    assert "warning: unresolved module y" in result.output


def test_fetch_entity_types_tells_unfetchable_from_unpublished(monkeypatch):
    from ibek.pattern_cmds.schema import SchemaFetchError, SchemaNotFoundError

    def raises(error):
        def fetch(image):
            raise error

        return fetch

    monkeypatch.setattr(
        vendor_patterns, "_fetch_base_schema", raises(SchemaNotFoundError("404"))
    )
    assert vendor_patterns.fetch_entity_types(VAC) is None

    for error in (SchemaFetchError("timed out"), OSError("unreachable")):
        monkeypatch.setattr(vendor_patterns, "_fetch_base_schema", raises(error))
        with pytest.raises(vendor_patterns.SchemaUnavailableError, match=VAC):
            vendor_patterns.fetch_entity_types(VAC)

    monkeypatch.setattr(
        vendor_patterns, "_fetch_base_schema", lambda image: _schema(SCHEMAS[VAC])
    )
    assert vendor_patterns.fetch_entity_types(VAC) == SCHEMAS[VAC]


def test_failed_pattern_add_is_an_error(tmp_path: Path, ibek, monkeypatch):
    def run(*args: str):
        return subprocess.CompletedProcess(args, 1, "", "network down")

    monkeypatch.setattr(vendor_patterns, "_ibek", run)
    instance = _instance(tmp_path, VAC)

    report = add_patterns(ENTITIES, instance / "config" / "ioc.yaml")

    error = f"ibek pattern add {ATTO.ref} failed: network down"
    assert report.errors == [error]
    assert error in report.warnings


def test_pattern_errors_reach_the_conversion_result(tmp_path: Path, monkeypatch):
    def failing(entities, ioc_yaml, image, image_types):
        return vendor_patterns.PatternReport(warnings=["e"], errors=["e"])

    monkeypatch.setattr(convert, "add_patterns", failing)
    result = convert.convert_file(SAMPLE, tmp_path / "ioc.yaml", "schema")
    assert result.pattern_errors == ["e"]

    def crash(entities, ioc_yaml, image, image_types):
        raise OSError("read-only")

    monkeypatch.setattr(convert, "add_patterns", crash)
    result = convert.convert_file(SAMPLE, tmp_path / "ioc.yaml", "schema")
    assert result.pattern_errors == ["runtime patterns not added: read-only"]


def test_models_created_by_other_modules_are_vendored(
    tmp_path: Path, ibek, monkeypatch
):
    """A model that only a build-time model creates, as SR-VA's create
    mks937a ones, is selected too: ibek cannot see that sub-entity."""
    monkeypatch.setattr(
        vendor_patterns,
        "generic_sub_entities",
        lambda: {("SRVA", "space"): frozenset({"attocubeInterf.ids3020"})},
    )
    monkeypatch.setattr(
        vendor_patterns, "generic_modules", lambda: frozenset({"asyn", "SRVA"})
    )
    instance = _instance(tmp_path, RUNTIME)
    entities = [*ENTITIES[:2], {"type": "SRVA.space", "name": "s"}]

    add_patterns(entities, instance / "config" / "ioc.yaml")

    assert ibek[0] == (
        "pattern", "add", ATTO.ref, str(instance),
        "--model", "ids3010", "--model", "ids3020",
    )  # fmt: skip


def test_unknown_module_vendors_patterns_whole(tmp_path: Path, ibek):
    """A module with no support YAML here may create pattern entities nothing
    can see, as SR-VA's create mks937a ones when ibek-support-dls is not
    checked out, so the patterns are vendored whole."""
    instance = _instance(tmp_path, RUNTIME)
    entities = [*ENTITIES, {"type": "SRVA.space", "name": "s"}]

    report = add_patterns(entities, instance / "config" / "ioc.yaml")

    adds = [c for c in ibek if c[:2] == ("pattern", "add")]
    assert adds == [
        ("pattern", "add", ATTO.ref, str(instance)),
        ("pattern", "add", SCROLL.ref, str(instance)),
    ]
    assert (
        report.warnings.count(
            "no support YAML in ibek-support* for SRVA: runtime patterns are "
            "vendored whole, not by model"
        )
        == 1
    )


def _plugins(tmp_path: Path) -> Pattern:
    """A detectorPlugins pattern whose stats.xml no model loads."""
    folder = tmp_path / "lib" / "detectorPlugins"
    folder.mkdir(parents=True)
    for name in ("detectorPlugins.ibek.support.yaml", "gda.template", "stats.xml"):
        (folder / name).write_text("")
    return Pattern(
        library="ibek-runtime-support",
        module="detectorPlugins",
        version="0.5.0",
        models=frozenset({"gdaPlugins"}),
        support_yaml=folder / "detectorPlugins.ibek.support.yaml",
    )


def test_files_no_model_loads_are_always_vendored(tmp_path: Path, ibek, monkeypatch):
    """A file a model only names as an argument, as detectorPlugins'
    gdaPluginsStats.xml, is vendored with --only: --model cannot find it."""
    plugins = _plugins(tmp_path)
    monkeypatch.setattr(FakeIndex, "plan", lambda self, e: PatternPlan([plugins]))
    instance = _instance(tmp_path, RUNTIME)

    add_patterns(
        [{"type": "detectorPlugins.gdaPlugins", "CAM": "c"}],
        instance / "config" / "ioc.yaml",
    )

    assert ibek[0][2:] == (
        plugins.ref,
        str(instance),
        "--model",
        "gdaPlugins",
        "--only",
        "stats.xml",
    )


def test_model_selection_vendors_the_templates_it_includes(tmp_path: Path):
    """``--model`` vendors the pattern files a model's template msi-includes:
    lakeshore336.template includes three files no model loads (ibek#407)."""
    result = vendor_patterns._ibek(
        "pattern", "add", "ibek-runtime-streamdevice:lakeshore336", str(tmp_path),
        "--model", "lakeshore336", "--source", str(PATTERN_LIBRARY),
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    vendored = {p.name for p in (tmp_path / "config").iterdir()}
    assert {
        "lakeshore336loop.template",
        "lakeshoreAout.template",
        "lakeshore336-FirmwareVersion.template",
    } <= vendored


def test_unknown_module_widens_a_selected_lock(tmp_path: Path, ibek, monkeypatch):
    """A lock with the selection builder2ibek gave it is added again whole when
    an unknown module turns up."""
    plugins = _plugins(tmp_path)
    monkeypatch.setattr(FakeIndex, "plan", lambda self, e: PatternPlan([plugins]))
    instance = _instance(tmp_path, RUNTIME)
    (instance / "runtime-lock.yaml").write_text(
        LOCK.replace("version: 1", "version: 4")
        .replace("attocubeInterf", "detectorPlugins")
        .replace("version: 0.1.0", "version: 0.5.0")
        .replace(
            "    files: {}",
            "    select:\n      only:\n      - stats.xml\n"
            "      models:\n      - gdaPlugins\n    files: {}",
        )
    )
    entities = [{"type": "detectorPlugins.gdaPlugins", "CAM": "c"}]

    add_patterns([*entities, {"type": "SRVA.space"}], instance / "config" / "ioc.yaml")

    assert ibek[0] == ("pattern", "add", plugins.ref, str(instance))
