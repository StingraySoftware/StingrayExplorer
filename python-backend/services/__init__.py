"""Services for Stingray Explorer backend."""

from .scientific_compatibility import install_extended_precision_sort_check

# Before any service builds an EventList from long double times.
install_extended_precision_sort_check()

from .state_manager import StateManager
from .data_service import DataService
from .lightcurve_service import LightcurveService
from .spectrum_service import SpectrumService
from .timing_service import TimingService

__all__ = [
    "StateManager",
    "DataService",
    "LightcurveService",
    "SpectrumService",
    "TimingService",
]
