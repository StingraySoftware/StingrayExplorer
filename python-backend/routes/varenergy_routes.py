"""
API routes for var-energy spectrum operations.

Implemented per docs/superpowers/plans/2026-07-29-quicklook-remaining-pages.md.
"""

import asyncio
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.analysis_jobs import submit_event_job
from models.event_selection import NonSpectralEventSelection

from services.color_service import ColorService
from services.varenergy_service import VarEnergyService

router = APIRouter()


def get_varenergy_service(request: Request) -> VarEnergyService:
    """Get VarEnergyService instance from app state."""
    return VarEnergyService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


def get_color_service(request: Request) -> ColorService:
    """Get ColorService instance from app state."""
    return ColorService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


BandEdge = Annotated[float, Field(ge=0)]
Band = tuple[BandEdge, BandEdge]


class ColorEvolutionRequest(BaseModel):
    """Colours and intensity per segment (EventList.get_color_evolution and
    get_intensity_evolution). Bands are half-open [low, high) in keV, or PI
    channels with use_pi; a colour is hard-band over soft-band counts."""

    model_config = ConfigDict(allow_inf_nan=False)

    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    color1_soft: Band
    color1_hard: Band
    color2_soft: Optional[Band] = None
    color2_hard: Optional[Band] = None
    intensity_band: Band
    # None: every good-time interval is one segment (Stingray's default).
    segment_size: Optional[float] = Field(default=None, gt=0)
    hid_color: Literal["color1", "color2"] = "color1"
    use_pi: bool = False

    @model_validator(mode="after")
    def _ordered_bands(self):
        for field in (
            "color1_soft",
            "color1_hard",
            "color2_soft",
            "color2_hard",
            "intensity_band",
        ):
            band = getattr(self, field)
            if band is not None and not band[0] < band[1]:
                raise ValueError(f"{field}: lower edge must be below the upper edge")
        if (self.color2_soft is None) != (self.color2_hard is None):
            raise ValueError("color2_soft and color2_hard must be given together")
        if self.hid_color == "color2" and self.color2_soft is None:
            raise ValueError("hid_color 'color2' needs the colour 2 bands")
        return self


class RmsSpectrumRequest(BaseModel):
    # No reference band: stingray's RmsSpectrum ignores ref_band for a single
    # event list, so exposing one would be a control that does nothing.
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    segment_size: float
    freq_min: float
    freq_max: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    norm: str = "frac"


class LagSpectrumRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    segment_size: float
    freq_min: float
    freq_max: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    ref_min: Optional[float] = None
    ref_max: Optional[float] = None


class ExcessVarianceRequest(BaseModel):
    # No frequency range and no segment_size: stingray's
    # ExcessVarianceSpectrum never reads freq_interval and ignores
    # segment_size entirely.
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    normalization: str = "fvar"


class VariableEnergySpectrumRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    segment_size: float
    freq_min: float
    freq_max: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    ref_min: Optional[float] = None
    ref_max: Optional[float] = None


class CovarianceSpectrumRequest(BaseModel):
    # Unsegmented page: the single segment spans the longest good-time
    # interval, so there is no segment_size field here.
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    freq_min: float
    freq_max: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    ref_min: Optional[float] = None
    ref_max: Optional[float] = None
    norm: str = "abs"


class AvgCovarianceSpectrumRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[NonSpectralEventSelection] = None
    # Optional: also store the result under this name (General I/O, projects).
    background: bool = False
    output_name: Optional[str] = None
    bin_time: float
    segment_size: float
    freq_min: float
    freq_max: float
    energy_min: float
    energy_max: float
    n_bands: int = 5
    log_bands: bool = False
    ref_min: Optional[float] = None
    ref_max: Optional[float] = None
    norm: str = "abs"


@router.post("/rms-spectrum")
async def rms_spectrum(
    request: RmsSpectrumRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute the rms spectrum as a function of energy."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_rms_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.rms_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        segment_size=request.segment_size,
        freq_min=request.freq_min,
        freq_max=request.freq_max,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        norm=request.norm,
    )


@router.post("/lag-spectrum")
async def lag_spectrum(
    request: LagSpectrumRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute the time-lag spectrum as a function of energy."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_lag_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.lag_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        segment_size=request.segment_size,
        freq_min=request.freq_min,
        freq_max=request.freq_max,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        ref_min=request.ref_min,
        ref_max=request.ref_max,
    )


@router.post("/excess-variance")
async def excess_variance(
    request: ExcessVarianceRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute the excess-variance spectrum as a function of energy."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_excess_variance_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.excess_variance_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        normalization=request.normalization,
    )


@router.post("/variable-energy-spectrum")
async def variable_energy_spectrum(
    request: VariableEnergySpectrumRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute counts, fractional rms and lag spectra in one pass."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_variable_energy_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.variable_energy_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        segment_size=request.segment_size,
        freq_min=request.freq_min,
        freq_max=request.freq_max,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        ref_min=request.ref_min,
        ref_max=request.ref_max,
    )


@router.post("/covariance-spectrum")
async def covariance_spectrum(
    request: CovarianceSpectrumRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute the covariance spectrum over the whole observation."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_covariance_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.covariance_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        freq_min=request.freq_min,
        freq_max=request.freq_max,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        ref_min=request.ref_min,
        ref_max=request.ref_max,
        norm=request.norm,
    )


@router.post("/avg-covariance-spectrum")
async def avg_covariance_spectrum(
    request: AvgCovarianceSpectrumRequest,
    http_request: Request,
    service: VarEnergyService = Depends(get_varenergy_service),
):
    """Compute the segment-averaged covariance spectrum."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "varenergy_averaged_covariance_spectrum", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.avg_covariance_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        bin_time=request.bin_time,
        segment_size=request.segment_size,
        freq_min=request.freq_min,
        freq_max=request.freq_max,
        energy_min=request.energy_min,
        energy_max=request.energy_max,
        n_bands=request.n_bands,
        log_bands=request.log_bands,
        ref_min=request.ref_min,
        ref_max=request.ref_max,
        norm=request.norm,
    )


@router.post("/color-evolution")
async def color_evolution(
    request: ColorEvolutionRequest,
    http_request: Request,
    service: ColorService = Depends(get_color_service),
):
    """Colour-colour and hardness-intensity diagram values per segment."""
    if request.background:
        return await asyncio.to_thread(
            submit_event_job, service, http_request.app.state.job_manager,
            "color_evolution", request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.color_evolution,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        output_name=request.output_name,
        color1_soft=request.color1_soft,
        color1_hard=request.color1_hard,
        color2_soft=request.color2_soft,
        color2_hard=request.color2_hard,
        intensity_band=request.intensity_band,
        segment_size=request.segment_size,
        hid_color=request.hid_color,
        use_pi=request.use_pi,
    )
