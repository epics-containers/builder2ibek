import os
import subprocess
from pathlib import Path

import typer

from builder2ibek import __version__
from builder2ibek.beamline2yaml import (
    DLS_GITLAB,
    beamline2yaml_cli,
    gitlab_image_types,
)
from builder2ibek.convert import convert_file
from builder2ibek.db2autosave import parse_templates
from builder2ibek.dbcompare import compare_dbs
from builder2ibek.devc7 import DLS_SW, devc7_cli
from builder2ibek.hardware_status import hardware_status
from builder2ibek.migrate_autosave import migrate_folder
from builder2ibek.patterns import BeamlinePatternError
from builder2ibek.reconvert import reconvert_cli
from builder2ibek.seed_autosave import (
    check_autosave,
    default_namespace,
    seed_autosave,
)

cli = typer.Typer()


def version_callback(value: bool):
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@cli.callback()
def main(
    version: bool | None = typer.Option(
        None,
        "--version",
        callback=version_callback,
        is_eager=True,
        help="Print the version of builder2ibek and exit",
    ),
):
    """Convert xmlbuilder assets to epics-containers assets"""
    # ibek fetches a GitLab-hosted generic IOC's schema only from listed hosts
    if not os.getenv("IBEK_GITLAB_HOSTS"):
        os.environ["IBEK_GITLAB_HOSTS"] = DLS_GITLAB


@cli.command()
def xml2yaml(
    xml: Path = typer.Argument(..., help="Filename of the builder XML file"),
    yaml: Path = typer.Option(..., help="Output file"),
    schema: str = typer.Option(
        "/epics/ibek-defs/ioc.schema.json",
        help="Generic IOC schema (added to top of the yaml output)",
    ),
    description: str = typer.Option(
        "",
        help="Short description of the IOC's device (e.g. 'Geobrick 06')",
    ),
    blgui: bool = typer.Option(
        False,
        "--blgui/--no-blgui",
        help="Emit BLGui.status / BLGui.device entities (DEVSTA and INFO PVs). "
        "Only for generic IOCs whose binary includes the BLGui module; "
        "otherwise BLGui entities are dropped.",
    ),
    image: str | None = typer.Option(
        None,
        help="Generic IOC image to plan against, in place of the one values.yaml "
        "names; set in a values.yaml that still has the placeholder",
    ),
):
    """
    Convert a builder XML IOC to an ibek ioc.yaml.

    Given services/<ioc>/config/ioc.yaml in a services repo, each
    ibek-runtime-streamdevice or ibek-runtime-support pattern the IOC uses is
    added with `ibek pattern add`, at the library's latest release. A
    pattern-only IOC gets the latest ioc-streamdevice-runtime image in
    values.yaml; any other IOC keeps its image and skips the patterns that image
    installs. Elsewhere the patterns are only listed. BUILDER2IBEK_PATTERN_TAG,
    BUILDER2IBEK_SUPPORT_PATTERN_TAG and BUILDER2IBEK_RUNTIME_TAG fix the
    ibek-runtime-streamdevice, ibek-runtime-support and image tags.

    A beamline module (BL<nn><x>, e.g. BL21I) comes only from its
    ibek-runtime-support pattern. Each of its entities the pattern does not
    take, and each entity that refers to one, is left out of the ioc.yaml with
    a warning, and listed in a comment at the top of the ioc.yaml for manual
    review. An IOC with beamline entities fails to convert when the pattern
    libraries cannot be indexed, e.g. with no network.

    --image names the generic IOC image to plan against in place of the one in
    values.yaml: patterns it installs are left out, and a values.yaml that
    still has the placeholder gets it. A GitLab generic IOC that beamline2yaml
    knows, which publishes no schema, is matched on the modules its Dockerfile
    builds and the patterns it copies from its ibek-runtime-streamdevice
    submodule, at the commit that pins, as
    beamline2yaml matches it. Each module the IOC uses is reported as a
    pattern, build-time (compiled into the image) or unresolved: a module no
    image here builds and no runtime pattern takes, so nothing can run it.

    ADPandABlocks PandAs become fastcs-pandablocks instances instead. An IOC
    that holds only PandAs and boilerplate becomes one fastcs instance in place
    of the ioc.yaml: given services/<ioc>/config/ioc.yaml, it writes
    services/<ioc>/values.yaml and config/controller.yaml. Otherwise each PandA
    gets its own instance, named from its PV prefix, as a sibling of the IOC's
    folder (services/<prefix>/), and the ioc.yaml keeps the other devices.
    A PandA another instance already serves (same prefix or box) is refused
    with a warning, and an existing instance is never overwritten.
    """
    image_types = None
    if image:
        # a GitLab generic IOC publishes no schema: match it as beamline2yaml does
        image_types, problem = gitlab_image_types(image)
        if problem:
            typer.echo(f"warning: {image}: {problem}", err=True)
    try:
        result = convert_file(
            xml,
            yaml,
            schema,
            description=description,
            blgui=blgui,
            image=image,
            image_types=image_types,
        )
    except (FileExistsError, BeamlinePatternError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    for note in result.notes:
        typer.echo(note)
    for warning in result.warnings:
        typer.echo(f"warning: {warning}", err=True)


@cli.command()
def beamline2yaml(
    beamline: str = typer.Argument(
        ..., help="Beamline prefix of the BUILDER (e.g. 'BL08J' or 'i08')"
    ),
    services_repo: Path = typer.Option(
        ..., "--services-repo", help="Path to the beamline services repo"
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Write and convert the planned folders (default: print the plan only)",
    ),
    validate: bool = typer.Option(
        True,
        "--validate/--no-validate",
        help="With --apply, schema-validate each ioc.yaml with ibek generate2",
    ),
    only: list[str] = typer.Option(
        [], "--only", help="Limit to specific ioc-names (repeatable)"
    ),
    descriptions_json: Path | None = typer.Option(
        None,
        "--descriptions-json",
        help="JSON object mapping ioc-name -> one-line description",
    ),
    json_out: bool = typer.Option(
        False, "--json", help="Emit the plan as JSON on stdout"
    ),
    init_dir: Path | None = typer.Option(
        None, help="DLS init configuration [default: <dls-sw>/prod/etc/init]"
    ),
    redirect_table: Path | None = typer.Option(
        None,
        help="DLS IOC redirector table "
        "[default: <dls-sw>/prod/etc/redirector/redirect_table]",
    ),
    dls_sw: Path = typer.Option(
        DLS_SW, help="Root that /dls_sw paths resolve under (for tests)"
    ),
):
    """
    Convert every IOC in a beamline's BUILDER to an ibek services folder.

    Plans each XML IOC (work area, else latest prod; macro templates left
    out): a new folder or a dev-c7 legacy one is made from .ioc_template with
    a generic IOC image chosen from the modules it uses; a dedicated PandA IOC
    becomes a fastcs-pandablocks instance; an existing ibek folder is left to
    reconvert. An IOC that cannot run (no generic IOC image, an unresolved
    module, or a non-Linux target) is blocked: it is reported, no folder is
    written and a dev-c7 legacy folder is kept. Whether each IOC is live is
    reported; a live IOC's values.yaml warns to stop it on its server first.
    --apply writes the folders, runs xml2yaml with the chosen image (which adds
    runtime patterns) and schema-validates each ioc.yaml with ibek generate2;
    no IOC is started. It writes nothing when a pattern library, GitHub or
    GitLab lookup failed, and puts a replaced legacy folder back when its
    conversion or a runtime pattern fails. An IOC that fails the schema check
    keeps its folder and is reported. GitLab generic IOCs in a private project
    need GITLAB_TOKEN.
    """
    code = beamline2yaml_cli(
        beamline,
        services_repo,
        apply=apply,
        validate=validate,
        only=list(only) or None,
        descriptions_json=descriptions_json,
        json_out=json_out,
        init_dir=init_dir,
        redirect_table=redirect_table,
        dls_sw=dls_sw,
    )
    if code:
        raise typer.Exit(code)


@cli.command()
def autosave(
    out_folder: Path = typer.Option(
        ".", help="Output folder to write autosave request files"
    ),
    db_list: list[Path] = typer.Argument(
        ..., help="List of DB templates with autosave comments"
    ),
):
    """
    Convert DLS autosave DB template comments into autosave req files
    """
    parse_templates(out_folder, db_list)


@cli.command()
def migrate_autosave(
    input_folder: Path = typer.Argument(
        Path("."),
        help="Folder holding the legacy <IOC>_N.sav set (default: cwd)",
    ),
    output_folder: Path = typer.Argument(
        Path("."),
        help="Folder to write autosave_{positions,settings}.sav into (default: cwd)",
    ),
    from_stem: str = typer.Option(
        None,
        "--from",
        "-f",
        help="IOC stem (e.g. BL19I-VA-IOC-01) selecting which <stem>_N.sav set "
        "to use. Only needed when the input folder holds more than one stem.",
    ),
    backup: bool = typer.Option(
        True,
        "--backup/--no-backup",
        help="Copy an existing destination to <file>.bak before overwriting",
    ),
    clean: bool = typer.Option(
        True,
        "--clean/--no-clean",
        help="Remove round-robin sibling files (.sav0/.savB/...) of each target "
        "so the IOC cannot restore a stale one (dated archives are kept)",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report changes without writing any files"
    ),
):
    """
    Convert the legacy DLS autosave save set into the ibek
    autosave_positions.sav / autosave_settings.sav files.

    The legacy set (<stem>_0.sav, _1.sav, _2.sav -- most recent save of each) is
    found automatically in the input folder and reformatted (a trailing .VAL is
    dropped) following the DLS pass convention: set 0 -> positions, sets 1+ ->
    settings. At restore the IOC applies the values it recognises and ignores
    the rest, so the new IOC's PV set is not needed.
    """
    try:
        migrate_folder(
            input_folder,
            output_folder,
            stem=from_stem,
            backup=backup,
            clean=clean,
            dry_run=dry_run,
        )
    except (FileNotFoundError, ValueError, subprocess.CalledProcessError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@cli.command("seed-autosave")
def seed_autosave_cmd(
    old_ioc: str = typer.Argument(..., help="The dev-c7 IOC, e.g. BL05I-EA-IOC-03"),
    new_iocs: list[str] = typer.Argument(
        ..., help="The ibek IOCs that replace it, e.g. bl05i-ea-adam-01"
    ),
    namespace: str = typer.Option(
        None,
        "--namespace",
        "-n",
        help="Kubernetes namespace of the new IOCs (default: from EC_TARGET)",
    ),
    autosave_dir: Path = typer.Option(
        None,
        help="Folder of the old IOC's <OLD>_N.sav files "
        "(default: the one /dls_sw/*/epics/autosave/<OLD>)",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Snapshot and convert, print what would be copied where; no kubectl",
    ),
):
    """
    Seed the autosave of new ibek IOCs from the dev-c7 IOC they replace.

    Snapshots the old IOC's latest <OLD>_N.sav files (retrying while one is
    being written), converts them as migrate-autosave does, and copies the
    result into /mounts/autosave/<new-ioc> through the namespace's
    *-epics-pvcs pod. Each new IOC gets the old IOC's whole save set.

    Cutover order: keep the new IOCs stopped (else they write an empty save
    first), run this, ec stop the old IOC, then ec deploy the new ones. The old
    IOC may keep running while this copies; settings changed after the copy
    are not carried over.
    """
    try:
        seed_autosave(
            old_ioc,
            new_iocs,
            namespace or default_namespace(),
            autosave_dir=autosave_dir,
            dry_run=dry_run,
        )
    except (FileNotFoundError, ValueError, subprocess.CalledProcessError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@cli.command("check-autosave")
def check_autosave_cmd(
    old_ioc: str = typer.Argument(..., help="The dev-c7 IOC, e.g. BL05I-EA-IOC-03"),
    new_iocs: list[str] = typer.Argument(
        ..., help="The ibek IOCs seeded from it, e.g. bl05i-ea-adam-01"
    ),
    services_repo: Path = typer.Option(
        Path("."), help="Services repo holding services/<new-ioc>/config/ioc.yaml"
    ),
    autosave_dir: Path = typer.Option(
        None,
        help="Folder of the old IOC's <OLD>_N.sav files "
        "(default: the one /dls_sw/*/epics/autosave/<OLD>)",
    ),
):
    """
    Check that new ibek IOCs restored the autosave seeded from the old IOC.

    Compares every value the old IOC saved (its <OLD>_N.sav files, the seed's
    source) under the device prefixes a new IOC's ioc.yaml names with the live
    PV, read with caget, and prints autosave's own verdict,
    <autosave P>SR_rebootStatusStr. Run it after the new IOCs have started. A
    handful of differences can be normal (values a driver or device adjusts
    after restore); dozens mean the restore did not happen. caget needs the
    usual EPICS_CA_* environment.
    """
    try:
        check_autosave(old_ioc, new_iocs, services_repo, autosave_dir=autosave_dir)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc


@cli.command()
def db_compare(
    original: Path,
    new: Path,
    ignore: list[str] = typer.Option(
        [], help="List of record name sub strings to ignore"
    ),
    remove_duplicates: bool = typer.Option(
        False, help="Remove duplicate records in the original DB"
    ),
    skip_known: bool = typer.Option(
        True,
        "--skip-known/--no-skip-known",
        help="Ignore record differences known to come from the devIocStats "
        "upgrade (common to all ibek conversions)",
    ),
    output: Path | None = typer.Option(None, help="Output file"),
):
    """
    Compare two DB files and output the differences
    """

    compare_dbs(
        original,
        new,
        ignore=ignore,
        remove_duplicates=remove_duplicates,
        skip_known=skip_known,
        output=output,
    )


@cli.command()
def reconvert(
    beamline: str = typer.Argument(..., help="Beamline prefix (e.g. 'i21' or 'BL21I')"),
    services_repo: Path = typer.Option(
        ..., "--services-repo", help="Path to the beamline services repo"
    ),
    validate: bool = typer.Option(
        True,
        "--validate/--no-validate",
        help="Schema-validate each reconverted ioc.yaml with ibek generate2",
    ),
    descriptions_json: Path | None = typer.Option(
        None,
        "--descriptions-json",
        help="Optional JSON object mapping ioc-name -> one-line description. "
        "Overrides descriptions read from existing ioc.yaml files.",
    ),
    only: list[str] = typer.Option(
        [],
        "--only",
        help="Limit to specific ioc-names (repeatable, case-insensitive)",
    ),
    json_out: bool = typer.Option(
        False, "--json", help="Emit machine-readable JSON on stdout"
    ),
):
    """
    Re-run xml2yaml on all IOCs for a beamline's services repo and
    optionally schema-validate each result with ibek generate2. Sequential
    inside one EPICS_ROOT tempdir. An IOC whose existing ioc.yaml has
    BLGui.* entities is reconverted with --blgui, which
    regenerates them from the XML. ADPandABlocks PandAs are written as
    fastcs-pandablocks instances, as xml2yaml does; those are not validated.
    """
    reconvert_cli(
        beamline,
        services_repo,
        validate=validate,
        descriptions_json=descriptions_json,
        only=list(only) or None,
        json_out=json_out,
    )


@cli.command("dev-c7")
def dev_c7(
    beamline: str = typer.Argument(
        ..., help="Beamline prefix of the IOCs to add (e.g. 'BL08J' or 'i08')"
    ),
    services_repo: Path = typer.Option(
        ..., "--services-repo", help="Path to the beamline services repo"
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Write the planned folders (default: print the plan only). "
        "An existing folder is never overwritten.",
    ),
    json_out: bool = typer.Option(
        False, "--json", help="Emit the plan as JSON on stdout"
    ),
    init_dir: Path | None = typer.Option(
        None,
        help="DLS init configuration: <server>/soft-iocs and real-iocs "
        "[default: <dls-sw>/prod/etc/init]",
    ),
    redirect_table: Path | None = typer.Option(
        None,
        help="DLS IOC redirector table: IOC name -> boot script "
        "[default: <dls-sw>/prod/etc/redirector/redirect_table]",
    ),
    dls_sw: Path = typer.Option(
        DLS_SW, help="Root that /dls_sw paths resolve under (for tests)"
    ),
):
    """
    Add every live Linux IOC with a beamline prefix to a services repo as a
    dev-c7 legacy IOC, running the build it boots from today.

    Live IOCs are those in the init launch lists; each one's version comes
    from the redirect table. Live IOCs with no redirect entry, Windows,
    vxWorks and RTEMS IOCs, IOCs that already have a services folder, and
    retired IOCs are reported and left out. The IOCs keep running on their
    servers: never deploy a folder while its IOC runs there.
    """
    code = devc7_cli(
        beamline,
        services_repo,
        apply=apply,
        json_out=json_out,
        init_dir=init_dir,
        redirect_table=redirect_table,
        dls_sw=dls_sw,
    )
    if code:
        raise typer.Exit(code)


@cli.command("hardware-status")
def hardware_status_cmd(
    services_repo: Path = typer.Argument(
        ..., help="Path to the beamline services repo"
    ),
):
    """
    Write a beamline's Phoebus hardware status screen,
    synoptic/hardware-status/hardware-status.bob, from the IOC instances in
    the services repo and the entities in their config/ioc.yaml.

    It reads synoptic/hardware-status/hardware-status.yaml in the services
    repo for the title, the service prefixes, row labels, external IOCs and
    services to skip. Re-run it whenever an IOC is added, renamed or converted.
    """
    try:
        out, iocs, devices = hardware_status(services_repo)
    except (FileNotFoundError, ValueError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(f"{out}: {iocs} IOCs, {devices} devices")


if __name__ == "__main__":
    cli()
