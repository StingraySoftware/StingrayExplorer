"""Services for Stingray Explorer backend."""

from .scientific_compatibility import install_extended_precision_sort_check

# Before any service builds an EventList from long double times, so the
# service imports below must follow this call.
install_extended_precision_sort_check()

from .state_manager import StateManager  # noqa: E402
from .data_service import DataService  # noqa: E402
from .lightcurve_service import LightcurveService  # noqa: E402
from .spectrum_service import SpectrumService  # noqa: E402
from .timing_service import TimingService  # noqa: E402

__all__ = [
    "StateManager",
    "DataService",
    "LightcurveService",
    "SpectrumService",
    "TimingService",
]
