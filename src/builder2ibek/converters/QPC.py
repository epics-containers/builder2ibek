"""
QPC converts to the ibek-runtime-streamdevice QPC pattern, whose models mirror
builder.py: a digitelQpc keeps its name, which each digitelQpcIonp names as its
QPC, and the pattern renders unit, spon and spoff as builder.py does.
"""

from builder2ibek.converters.globalHandler import globalHandler
from builder2ibek.types import Entity, Generic_IOC

xml_component = "QPC"


@globalHandler
def handler(entity: Entity, entity_type: str, ioc: Generic_IOC):
    """
    XML to YAML specialist convertor function for the QPC support module
    """
    if entity_type == "digitelQpcIonp":
        # nothing refers to an ion pump
        entity.remove("name")
