"""Local privacy-preserving collaborative subtitle editor."""

from .workspace import Workspace
from .merge import merge_documents
from .privacy import assert_clean, scan_for_leaks
from .provenance import (
    Edition,
    OccupancyDesk,
    ProvenanceLedger,
    borrowed,
    edited,
    places_of,
    placed,
    provenance_delta,
    provenance_subtract,
)

__all__ = [
    "Workspace",
    "merge_documents",
    "scan_for_leaks",
    "assert_clean",
    "Edition",
    "ProvenanceLedger",
    "OccupancyDesk",
    "placed",
    "borrowed",
    "edited",
    "places_of",
    "provenance_delta",
    "provenance_subtract",
]
__version__ = "1.1.0"
