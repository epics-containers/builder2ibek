"""
Generic XML to YAML conversion functions
"""

import io
import logging
import re
from collections import Counter
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path
from typing import Any

from ibek.globals import IOC_SCHEMA_NAME
from ruamel.yaml import YAML, CommentedMap

from builder2ibek.builder import Builder, Element
from builder2ibek.converters.records import RECORDS_DB, generated, keep_own_records_db
from builder2ibek.fastcs_panda import record_wont_convert, split_pandas, write_fastcs
from builder2ibek.moduleinfos import finalizers, module_infos, resetters
from builder2ibek.patterns import (
    SUPPORT_LIBRARY,
    BeamlinePatternError,
    DroppedEntity,
    PatternIndex,
    drop_beamline_entities,
    is_beamline_module,
    module_of,
    pattern_index,
)
from builder2ibek.support_defaults import (
    builder_module_target,
    fill_empty_attributes,
    keep_text_attributes,
    strip_defaults,
)
from builder2ibek.types import Entity, Generic_IOC
from builder2ibek.vendor_patterns import ModuleStatus, add_patterns, instance_folder

log = logging.getLogger(__name__)


@dataclass
class ConvertResult:
    """What convert_file wrote, and the warnings for the user"""

    warnings: list[str] = dc_field(default_factory=list)
    # what else was written, e.g. fastcs instances
    notes: list[str] = dc_field(default_factory=list)
    # False for a dedicated PandA IOC, which becomes a fastcs instance instead
    ioc_yaml_written: bool = True
    # fastcs-pandablocks instance folders written, or re-run and left alone
    fastcs_instances: list[Path] = dc_field(default_factory=list)
    # PandA prefixes refused because another instance already serves them
    refused: list[str] = dc_field(default_factory=list)
    # how each module of the ioc.yaml runs: pattern, build-time or unresolved
    modules: list[ModuleStatus] = dc_field(default_factory=list)
    # runtime patterns that were to be added and were not (also warnings)
    pattern_errors: list[str] = dc_field(default_factory=list)


def convert_file(
    xml: Path,
    yaml: Path,
    schema: str,
    description: str = "",
    blgui: bool = False,
    image: str | None = None,
    image_types: frozenset[str] | None = None,
) -> ConvertResult:
    def tidy_up(yaml):
        # add blank lines between major fields
        for field in [
            "ioc_name",
            "description",
            "post_db_files",
            "entities",
            "  - type",
        ]:
            yaml = re.sub(rf"(\n{field})", "\n\\g<1>", yaml)
        if dropped:
            # below the schema header, which ibek pattern add rewrites
            header, _, rest = yaml.partition("\n")
            yaml = f"{header}\n\n{dropped_comment(dropped)}{rest}"
        return yaml

    """
    Convert a single builder XML file into a single ibek YAML

    An IOC with ADPandABlocks PandAs also gets fastcs-pandablocks instances,
    written next to the ioc.yaml (see builder2ibek.fastcs_panda); a dedicated
    PandA IOC gets only that, and no ioc.yaml.

    The runtime patterns the IOC uses are added to its services-repo instance,
    or only reported when there is none (see builder2ibek.vendor_patterns). An
    entity of a beamline module that its runtime pattern does not take is left
    out, with a warning and a comment in the ioc.yaml that lists it for manual
    review (see builder2ibek.patterns.drop_beamline_entities). Raises
    BeamlinePatternError, writing nothing, when the IOC has beamline entities
    and ibek-runtime-support cannot be indexed. Each module the IOC uses is
    reported as pattern, build-time or unresolved (see
    builder2ibek.vendor_patterns). ``image`` is the generic IOC image to plan
    against in place of the one the instance's values.yaml names, and
    ``image_types`` its entity types when its published schema cannot be
    fetched (a GitLab image matched on its Dockerfile).

    The ioc.yaml's ``$schema`` header names ``schema``, except in a
    services-repo instance: there it names the instance's own
    ``../ioc.schema.json``: the header the services repo's
    ``ibek-ioc-schema`` pre-commit hook (``ibek pattern schema``) writes
    whenever it generates the schema, and leaves alone when it cannot.

    Returns what was written and the IOC's warnings, one per dropped entity
    type plus any others; the caller reports them to the user.
    """
    builder = Builder()
    builder.load(xml)
    ioc = dispatch(builder, xml, yaml.parent, description=description, blgui=blgui)
    keep_own_records_db(ioc, yaml.parent)
    dropped = drop_unpatterned_entities(ioc)

    result = ConvertResult()
    split = ioc.panda_split
    if split is not None:
        fastcs = write_fastcs(xml.stem, split, yaml)
        result.fastcs_instances = fastcs.folders
        result.refused = [p.prefix for p in fastcs.refused]
        result.notes = fastcs.notes
        if not split.dedicated:
            record_wont_convert(ioc, split, fastcs.outcome())
        result.warnings = ioc.warnings() + fastcs.warnings
        if split.dedicated or fastcs.ioc_yaml_refused:
            result.ioc_yaml_written = False
            return result
    else:
        result.warnings = ioc.warnings()

    ruamel = YAML()

    ruamel.default_flow_style = False
    # this attribute is for internal use, remove before serialising
    delattr(ioc, "source_file")
    yaml_map = CommentedMap(ioc.model_dump())

    # add support yaml schema
    if instance_folder(yaml) is not None:
        schema = f"../{IOC_SCHEMA_NAME}"
    yaml_map.yaml_add_eol_comment(f"yaml-language-server: $schema={schema}", column=0)

    ruamel.indent(mapping=2, sequence=4, offset=2)

    yaml.parent.mkdir(parents=True, exist_ok=True)
    for name, text in ioc.side_files.items():
        print(f"writing {yaml.parent / name}")
        (yaml.parent / name).write_text(text)
    # with no raw records, a records.db that builder2ibek wrote is stale
    stale_records = yaml.parent / RECORDS_DB
    if (
        RECORDS_DB not in ioc.side_files
        and stale_records.is_file()
        and generated(stale_records)
    ):
        print(f"removing {stale_records}: the XML has no raw records")
        stale_records.unlink()
    with yaml.open("w") as stream:
        ruamel.dump(yaml_map, stream, transform=tidy_up)

    try:
        patterns = add_patterns(
            [dict(e) for e in ioc.entities], yaml, image, image_types
        )
        result.notes += patterns.notes
        result.warnings += patterns.warnings
        result.modules = patterns.modules
        result.pattern_errors = patterns.errors
    except Exception as e:  # noqa: BLE001 -- the ioc.yaml is written; never fail
        log.debug("adding runtime patterns failed", exc_info=True)
        result.warnings.append(f"runtime patterns not added: {e}")
        result.pattern_errors.append(f"runtime patterns not added: {e}")

    return result


IDENTIFYING_PARAMS = ("name", "P", "R")


def describe(entity: dict[str, Any]) -> str:
    """An entity's type and the parameters that identify it, for a warning."""
    names = [f"{p}={entity[p]}" for p in IDENTIFYING_PARAMS if p in entity]
    return f"{entity['type']} ({', '.join(names)})" if names else str(entity["type"])


def drop_unpatterned_entities(ioc: Generic_IOC) -> list[DroppedEntity]:
    """Take out of the IOC the beamline entities no runtime pattern takes.

    So too every entity of a beamline builder repo such as BL15I-BUILDER, which
    is never a pattern. Warns once for the dropped entities that share a type,
    identifying parameters and reason, with a count when there is more than
    one; a builder repo's entities are grouped by type alone. Returns the
    dropped entities for the ioc.yaml comment.
    Strips from each beamline entity kept the parameters its pattern model
    defaults to the same value. Raises BeamlinePatternError when the IOC has
    beamline entities and ibek-runtime-support cannot be indexed: nothing is
    written then.
    """
    modules = {module_of(e) for e in ioc.entities}
    beamline = sorted(filter(is_beamline_module, modules))
    if not beamline and not any(map(builder_module_target, modules)):
        return []
    errors: list[str] = []
    index: PatternIndex | None = None
    if beamline:
        try:
            index = pattern_index()
        except Exception as e:  # noqa: BLE001 -- raised below
            errors.append(str(e) or type(e).__name__)
        else:
            if SUPPORT_LIBRARY in index.failures:
                errors.append(index.failures[SUPPORT_LIBRARY] or "unknown error")
            errors += [
                index.module_failures[m] for m in beamline if m in index.module_failures
            ]
    if errors:
        error = "; ".join(errors)
        raise BeamlinePatternError(
            f"{Path(ioc.source_file).stem} uses beamline modules "
            f"{', '.join(beamline)}, which come only from runtime patterns, and "
            f"{SUPPORT_LIBRARY} cannot be indexed for them: {error}"
        )
    kept, dropped = drop_beamline_entities(ioc.entities, index)
    for entity in kept:
        if index is not None and is_beamline_module(module_of(entity)):
            index.strip_defaults(entity)  # type: ignore[arg-type]
    ioc.entities = list(kept)  # type: ignore[arg-type]
    stem = Path(ioc.source_file).stem

    def what(entity: dict[str, Any]) -> str:
        # a builder repo's content migrates by template, not by instance
        if builder_module_target(module_of(entity)):
            return str(entity["type"])
        return describe(entity)

    # entities alike, e.g. one template loaded many times, warn once
    counts = Counter(
        f"{stem}: dropped {what(dict(d.entity))} from the ioc.yaml for "
        f"manual review: {d.reason}"
        for d in dropped
    )
    ioc.extra_warnings += [
        warning if n == 1 else f"{warning} (x{n})" for warning, n in counts.items()
    ]
    return dropped


def dropped_comment(dropped: list[DroppedEntity]) -> str:
    """The ioc.yaml comment that lists the dropped entities for manual review."""
    ruamel = YAML()
    ruamel.default_flow_style = False
    ruamel.indent(mapping=2, sequence=4, offset=2)
    lines = [
        "# DROPPED FOR MANUAL REVIEW by builder2ibek. A beamline module comes only",
        "# from its runtime pattern (ibek-runtime-support), which does not take the",
        "# entities below, nor those that refer to them.",
    ]
    if any(builder_module_target(module_of(d.entity)) for d in dropped):
        lines += [
            "# A builder repo such as BL15I-BUILDER is never a pattern: its",
            "# templates migrate into the beamline module, such as BL15I.",
        ]
    lines += [
        "# Each is shown, commented out, as builder2ibek converted it, after the",
        "# reason it was dropped.",
    ]
    for d in dropped:
        lines += ["#", f"# Dropped: {d.reason}"]
        text = io.StringIO()
        ruamel.dump([dict(d.entity)], text)
        lines += [f"# {line}".rstrip() for line in text.getvalue().splitlines()]
    return "\n".join(lines) + "\n"


def dispatch(
    builder: Builder,
    filename,
    out_dir: Path | None = None,
    description: str = "",
    blgui: bool = False,
) -> Generic_IOC:
    """
    Dispatch every element in the XML to the correct convertor
    and build a generic IOC from the converted Entities

    out_dir is the folder the converted YAML is written to; convertors that
    generate additional files put them in ioc.side_files, which convert_file
    writes there only when it writes the ioc.yaml.
    """
    if not description:
        description = (
            "auto-generated by https://github.com/epics-containers/builder2ibek"
        )
    ioc = Generic_IOC(
        ioc_name="{{  _global.get_env('IOC_NAME') }}",
        description=description,
        # some default entities for all IOC instances
        entities=[
            {
                "type": "epics.EpicsEnvSet",
                "name": "EPICS_TZ",
                "value": "GMT0BST",
            },
            {
                "type": "epics.EpicsEnvSet",
                "name": "STREAM_PROTOCOL_PATH",
                "value": "/epics/runtime/protocol/",
            },
            {"type": "devIocStats.iocAdminSoft", "IOC": "{{ ioc_name | upper }}"},
        ],
        source_file=filename,
        out_dir=out_dir or Path(),
        blgui=blgui,
    )

    # PandAs become fastcs-pandablocks instances, not ioc.yaml entities
    ioc.panda_split = split_pandas(builder, ioc)

    # no converter carries state over from the IOC converted before this one
    for reset in resetters:
        reset()

    do_dispatch(builder, ioc)

    # whole-IOC post-processing once every element has been converted
    for finalize in finalizers:
        finalize(ioc)

    ioc.entities = placed(ioc.entities)

    return ioc


def placed(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    The entities in ioc.yaml order: those a converter placed first, then the
    rest in XML order, then those placed last
    """

    def placement(entity: dict[str, Any]) -> str:
        return entity.placement() if isinstance(entity, Entity) else ""

    return (
        [e for e in entities if placement(e) == "first"]
        + [e for e in entities if placement(e) not in ("first", "last")]
        + [e for e in entities if placement(e) == "last"]
    )


def do_dispatch(builder: Builder, ioc: Generic_IOC):
    # Generate complete generic list of entities for referencing in plugins.
    ioc.raw_entities = [make_entity(element) for element in builder.elements]

    for element in builder.elements:
        entity = convert_generic(element, ioc)

        do_one_element(element, entity, ioc)

        if entity in ioc.already_converted:
            # we don't want a duplicate, so ignore it
            continue

        ioc.already_converted.append(entity)

    ioc.entities = [reordered_params(e) for e in ioc.entities]  # type: ignore
    return ioc


def reordered_params(entity: dict[str, Any]) -> Entity:
    """The entity with its keys in ioc.yaml order, keeping its placement"""
    result = Entity(ordered_params(entity))
    if isinstance(entity, Entity):
        result.__dict__.update(entity.__dict__)
    return result


def ordered_params(entity: dict[str, Any]) -> dict[str, Any]:
    """
    An entity's keys in the order the ioc.yaml gives them: type first, then
    the module's param_order, then the rest alphabetically
    """
    param_orders = {
        info.yaml_component: info.param_order for info in module_infos.values()
    }
    order = param_orders.get(str(entity["type"]).split(".")[0], [])
    rest = sorted(
        ((k, v) for k, v in entity.items() if k != "type"),
        key=lambda kv: (
            order.index(kv[0]) if kv[0] in order else len(order),
            kv[0],
        ),
    )
    return {"type": entity["type"], **dict(rest)}


def do_one_element(element: Element, entity: Entity, ioc: Generic_IOC):
    # then dispatch to a specific handler if there is one
    assert isinstance(element, Element)

    if element.module in module_infos:
        info = module_infos[element.module]
        yaml_component = info.yaml_component
    else:
        # the fallback handler, under the XML's own module name; the shared
        # "generic" entry also serves DLS's generic module, so never change it
        info = module_infos["generic"]
        yaml_component = element.module

    entity.type = f"{yaml_component}.{element.name}"
    new_xml = info.handler(entity, element.name, ioc)
    # read now: making any other Entity resets this list
    after_entities = list(entity.get_after_entities())
    # if the handler added some new entities add them into the IOC
    extras = entity.get_extra_entities()
    if extras:
        for extra_entity in extras:
            fill_empty_attributes(extra_entity)
            drop_none_values(extra_entity)
            ioc.entities.append(extra_entity)
        # move the new entity to after these extras at it is likely to depend on them
        ioc.entities.remove(entity)
        ioc.entities.append(entity)

    # if the handler returns a new XML string, parse it and dispatch the
    # new entities it defines to the correct handler
    if new_xml:
        new_builder = Builder()
        new_builder.load_string(new_xml)
        ioc.entities.remove(entity)
        do_dispatch(new_builder, ioc)
    if entity.is_deleted():
        ioc.entities.remove(entity)
    else:
        add_defaults(entity, info.defaults)
    where = [i for i, e in enumerate(ioc.entities) if e is entity]
    for after_entity in reversed(after_entities if where else []):
        fill_empty_attributes(after_entity)
        drop_none_values(after_entity)
        ioc.entities.insert(where[0] + 1, after_entity)

    fill_empty_attributes(entity)
    keep_text_attributes(entity)
    drop_none_values(entity)

    # a beamline module's defaults are its pattern model's, which only
    # drop_unpatterned_entities knows
    if not is_beamline_module(module_of(entity)):
        strip_defaults(entity)


def drop_none_values(entity: dict[str, Any]):
    """Remove the parameters set to None, leaving them to the model default"""
    for key in list(entity.keys()):
        if entity[key] is None:
            del entity[key]


def add_defaults(entity: dict[str, Any], defaults: dict[str, dict[str, Any]]):
    this_entity_defaults = defaults.get(entity["type"])
    if this_entity_defaults:
        needed_defaults = {
            k: v for k, v in this_entity_defaults.items() if k not in entity
        }
        entity.update(needed_defaults)


def _has_leading_zero(val: str) -> bool:
    """Return True when a numeric string has meaningful leading zeros."""
    return len(val) > 1 and val[0] == "0" and val[1] != "."


_CROSS_REF_RE = re.compile(r"^\$\(([^)]+)\)$")


def _jinja_type_filter(raw_value: str | None) -> str:
    """Return the Jinja2 type filter for a raw XML attribute value."""
    try:
        f = float(raw_value)  # type: ignore
        if _has_leading_zero(raw_value):  # type: ignore
            return "string"
        return "int" if f.is_integer() else "float"
    except (ValueError, TypeError):
        return "string"


def make_entity(element: Element) -> Entity:
    """
    default Entity creation is a direct mapping
    of element name and attribute names/values to
    Entity type and argument names/values
    """

    entity = Entity()
    entity.type = f"{element.module}.{element.name}"
    entity.set_xml_attributes(element.attributes)

    for attribute_name, attribute_val in element.attributes.items():
        # detect cross-references like $(MRES) and convert to Jinja2 templates
        m = _CROSS_REF_RE.match(attribute_val)
        if m:
            ref_name = m.group(1)
            ref_val = element.attributes.get(ref_name)
            type_filter = _jinja_type_filter(ref_val)
            entity[attribute_name] = f"{{{{ {ref_name} | {type_filter} }}}}"
            continue

        # convert to numeric type if appropriate, otherwise Serialize will
        # put quotes around numbers in the YAML
        try:
            f = float(attribute_val)
            # Preserve leading zeros (e.g. "010", "00020") as strings —
            # they encode meaningful formatting (PV name segments, etc.)
            if _has_leading_zero(attribute_val):
                entity[attribute_name] = attribute_val
            elif f.is_integer():
                entity[attribute_name] = int(f)
            else:
                entity[attribute_name] = f
        except ValueError:
            entity[attribute_name] = attribute_val

    return entity


def convert_generic(element: Element, ioc: Generic_IOC) -> Entity:
    entity = make_entity(element)
    ioc.entities.append(entity)
    return entity
