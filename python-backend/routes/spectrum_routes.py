"""
API routes for spectrum operations.
"""

import asyncio
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from models.event_selection import EventSelection

from services.spectrum_service import SpectrumService
from services.dynamical_diagnostics import DiagnosticRequest, DiagnosticService
from services.cospectral_significance import CospectralRequest, CospectralService
from services.cross_products import CovarianceRequest, CrossNormalization, CrossProductService
from services.multitaper import MultitaperRequest, MultitaperService
from services.gti_periodogram import GtiPeriodogramRequest, GtiPeriodogramService
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.observation_average import ObservationAverageRequest, ObservationAverageService

router = APIRouter()


def get_spectrum_service(request: Request) -> SpectrumService:
    """Get SpectrumService instance from app state."""
    return SpectrumService(
        state_manager=request.app.state.state_manager,
        performance_monitor=request.app.state.performance_monitor,
    )


@router.post("/dynamical-diagnostic")
async def dynamical_diagnostic(request: DiagnosticRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        DiagnosticService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/observation-average")
async def observation_average(request: ObservationAverageRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        ObservationAverageService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/multitaper")
async def multitaper(request: MultitaperRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        MultitaperService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/gti-periodogram")
async def gti_periodogram(request: GtiPeriodogramRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        GtiPeriodogramService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/lightcurve-pair")
async def lightcurve_pair(request: CurvePairRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        CurvePairService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


class LombScargleRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    lightcurve_name: str = Field(min_length=1)
    expected_lightcurve_id: str | None = None
    freq_min: float = Field(gt=0)
    freq_max: float = Field(gt=0)
    n_freq: int = Field(ge=2, le=8192)
    weighted: bool = False
    output_name: str | None = None
    background: bool = False

    @model_validator(mode="after")
    def check_range(self):
        if self.freq_min >= self.freq_max:
            raise ValueError("Minimum frequency must be below maximum")
        return self


@router.post("/lomb-scargle")
async def lomb_scargle(request: LombScargleRequest, http_request: Request):
    from services.lomb_scargle import LombScargleService

    state = http_request.app.state
    return await asyncio.to_thread(
        LombScargleService(state.state_manager).calculate,
        **request.model_dump(exclude={"background"}),
        manager=state.job_manager if request.background else None,
    )


# Request Models
PowerNorm = Literal["leahy", "frac", "abs", "none"]
CreationNorm = Annotated[
    PowerNorm,
    BeforeValidator(lambda value: value.lower() if isinstance(value, str) else value),
]


class _SingleSourceRequest(BaseModel):
    """An event list (binned at dt, optionally selected) or a stored light curve."""

    event_list_name: Optional[str] = None
    expected_dataset_id: Optional[str] = None
    lightcurve_name: Optional[str] = None
    expected_lightcurve_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    dt: Optional[float] = None

    @model_validator(mode="after")
    def _one_source(self):
        if (self.event_list_name is None) == (self.lightcurve_name is None):
            raise ValueError("Give exactly one of event_list_name or lightcurve_name")
        if self.event_list_name is not None and self.dt is None:
            raise ValueError("dt is required to bin an event list")
        if self.expected_dataset_id is not None and self.event_list_name is None:
            raise ValueError("An expected dataset identity requires an event list")
        if self.expected_lightcurve_id is not None and self.lightcurve_name is None:
            raise ValueError(
                "An expected light curve identity requires a light curve source"
            )
        if self.lightcurve_name is not None and self.selection is not None:
            raise ValueError(
                "Photon selections apply to event lists; a light curve has no "
                "photons to select"
            )
        return self


class CreatePowerSpectrumRequest(_SingleSourceRequest):
    norm: CreationNorm = "leahy"
    output_name: Optional[str] = None
    background: bool = False


class CreateAveragedPowerSpectrumRequest(_SingleSourceRequest):
    stream_segments: bool = Field(default=False, strict=True)
    segment_size: float
    norm: CreationNorm = "leahy"
    output_name: Optional[str] = None
    background: bool = False


class CreateCrossSpectrumRequest(BaseModel):
    event_list_1_name: str
    event_list_2_name: str
    expected_dataset_ids: Optional[tuple[str, str]] = None
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    dt: float
    norm: CreationNorm = "leahy"
    output_name: Optional[str] = None
    background: bool = False


class CreateAveragedCrossSpectrumRequest(BaseModel):
    event_list_1_name: str
    event_list_2_name: str
    expected_dataset_ids: Optional[tuple[str, str]] = None
    selection_1: Optional[EventSelection] = None
    selection_2: Optional[EventSelection] = None
    dt: float
    segment_size: float
    norm: CreationNorm = "leahy"
    output_name: Optional[str] = None
    background: bool = False


class CreateDynamicalPowerSpectrumRequest(BaseModel):
    event_list_name: str
    expected_dataset_id: Optional[str] = None
    selection: Optional[EventSelection] = None
    dt: float
    segment_size: float
    norm: CreationNorm = "leahy"
    output_name: Optional[str] = None
    #: Run in a worker process as a cancellable background job.
    background: bool = False


class RebinSpectrumRequest(BaseModel):
    name: str
    rebin_factor: float
    log: bool = False
    output_name: Optional[str] = None
    expected_result_id: Optional[str] = None


class RenormalizeSpectrumRequest(BaseModel):
    name: str
    norm: PowerNorm
    output_name: str
    expected_result_id: Optional[str] = None


class WhiteNoiseLevelRequest(BaseModel):
    name: str
    expected_result_id: Optional[str] = None


class SubtractWhiteNoiseRequest(BaseModel):
    name: str
    output_name: str
    #: A measured level in the spectrum's normalisation; omit for ideal Poisson.
    level: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    expected_result_id: Optional[str] = None


class BandRmsRequest(BaseModel):
    name: str
    min_freq: float = Field(ge=0, allow_inf_nan=False)
    max_freq: float = Field(gt=0, allow_inf_nan=False)
    noise: Literal["poisson", "custom", "none"] = "poisson"
    noise_level: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    expected_result_id: Optional[str] = None


class SignificantPowersRequest(BaseModel):
    name: str
    threshold: float = Field(default=0.01, gt=0, le=1, allow_inf_nan=False)
    trial_correction: bool = True
    max_rows: int = Field(default=50, ge=1, le=1000)
    expected_result_id: Optional[str] = None


class ModulationUpperLimitRequest(BaseModel):
    name: str
    min_freq: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    max_freq: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    confidence: float = Field(default=0.95, gt=0, lt=1, allow_inf_nan=False)
    expected_result_id: Optional[str] = None


# Routes
@router.post("/power-spectrum")
async def create_power_spectrum(
    request: CreatePowerSpectrumRequest,
    http_request: Request,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Create a power spectrum from an EventList."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_spectrum_job,
            http_request.app.state.job_manager,
            "power_spectrum",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.create_power_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        lightcurve_name=request.lightcurve_name,
        expected_lightcurve_id=request.expected_lightcurve_id,
        selection=request.selection,
        dt=request.dt,
        norm=request.norm,
        output_name=request.output_name,
    )


@router.post("/averaged-power-spectrum")
async def create_averaged_power_spectrum(
    request: CreateAveragedPowerSpectrumRequest,
    http_request: Request,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Create an averaged power spectrum from an EventList."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_spectrum_job,
            http_request.app.state.job_manager,
            "averaged_power_spectrum",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.create_averaged_power_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        lightcurve_name=request.lightcurve_name,
        expected_lightcurve_id=request.expected_lightcurve_id,
        selection=request.selection,
        dt=request.dt,
        segment_size=request.segment_size,
        stream_segments=request.stream_segments,
        norm=request.norm,
        output_name=request.output_name,
    )


@router.post("/cross-spectrum")
async def create_cross_spectrum(
    request: CreateCrossSpectrumRequest,
    http_request: Request,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Create a cross spectrum from two EventLists."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_spectrum_job,
            http_request.app.state.job_manager,
            "cross_spectrum",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.create_cross_spectrum,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        expected_dataset_ids=request.expected_dataset_ids,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        dt=request.dt,
        norm=request.norm,
        output_name=request.output_name,
    )


@router.post("/averaged-cross-spectrum")
async def create_averaged_cross_spectrum(
    request: CreateAveragedCrossSpectrumRequest,
    http_request: Request,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Create an averaged cross spectrum from two EventLists."""
    if request.background:
        return await asyncio.to_thread(
            service.submit_spectrum_job,
            http_request.app.state.job_manager,
            "averaged_cross_spectrum",
            request.model_dump(exclude={"background"}),
        )
    return await asyncio.to_thread(
        service.create_averaged_cross_spectrum,
        event_list_1_name=request.event_list_1_name,
        event_list_2_name=request.event_list_2_name,
        expected_dataset_ids=request.expected_dataset_ids,
        selection_1=request.selection_1,
        selection_2=request.selection_2,
        dt=request.dt,
        segment_size=request.segment_size,
        norm=request.norm,
        output_name=request.output_name,
    )


@router.post("/dynamical-power-spectrum")
async def create_dynamical_power_spectrum(
    request: CreateDynamicalPowerSpectrumRequest,
    http_request: Request,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Create a dynamical power spectrum from an EventList.

    With ``background`` the same calculation runs in a worker process and the
    response names the job; its result is identical to a direct request.
    """
    if request.background:
        return await asyncio.to_thread(
            service.submit_dynamical_power_spectrum_job,
            http_request.app.state.job_manager,
            event_list_name=request.event_list_name,
            expected_dataset_id=request.expected_dataset_id,
            selection=request.selection,
            dt=request.dt,
            segment_size=request.segment_size,
            norm=request.norm,
            output_name=request.output_name,
        )
    return await asyncio.to_thread(
        service.create_dynamical_power_spectrum,
        event_list_name=request.event_list_name,
        expected_dataset_id=request.expected_dataset_id,
        selection=request.selection,
        dt=request.dt,
        segment_size=request.segment_size,
        norm=request.norm,
        output_name=request.output_name,
    )


@router.post("/rebin")
async def rebin_spectrum(
    request: RebinSpectrumRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Rebin a spectrum."""
    return await asyncio.to_thread(
        service.rebin_spectrum,
        name=request.name,
        rebin_factor=request.rebin_factor,
        log=request.log,
        output_name=request.output_name,
        expected_result_id=request.expected_result_id,
    )


@router.post("/complex-covariance")
async def complex_covariance(request: CovarianceRequest, http_request: Request):
    return await asyncio.to_thread(
        CrossProductService(http_request.app.state.state_manager).complex_covariance,
        request,
        getattr(http_request.app.state, "job_manager", None),
    )


@router.post("/cospectral-significance")
async def cospectral_significance(request: CospectralRequest, http_request: Request):
    state = http_request.app.state
    return await asyncio.to_thread(
        CospectralService(state.state_manager).run,
        request,
        getattr(state, "job_manager", None),
    )


@router.post("/renormalize-cross")
async def renormalize_cross(request: CrossNormalization, http_request: Request):
    return await asyncio.to_thread(
        CrossProductService(http_request.app.state.state_manager).renormalize_cross,
        request,
    )


@router.post("/renormalize")
async def renormalize_spectrum(
    request: RenormalizeSpectrumRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Store a power spectrum in another normalisation."""
    return await asyncio.to_thread(
        service.renormalize_spectrum,
        name=request.name,
        norm=request.norm,
        output_name=request.output_name,
        expected_result_id=request.expected_result_id,
    )


@router.post("/white-noise-level")
async def white_noise_level(
    request: WhiteNoiseLevelRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """The ideal Poisson white-noise level of a power spectrum."""
    return await asyncio.to_thread(
        service.white_noise_level,
        name=request.name,
        expected_result_id=request.expected_result_id,
    )


@router.post("/subtract-white-noise")
async def subtract_white_noise(
    request: SubtractWhiteNoiseRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Store a power spectrum with its white-noise level removed."""
    return await asyncio.to_thread(
        service.subtract_white_noise,
        name=request.name,
        output_name=request.output_name,
        level=request.level,
        expected_result_id=request.expected_result_id,
    )


@router.post("/band-rms")
async def band_rms(
    request: BandRmsRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Fractional rms and integrated power in a frequency band."""
    return await asyncio.to_thread(
        service.band_rms,
        name=request.name,
        min_freq=request.min_freq,
        max_freq=request.max_freq,
        noise=request.noise,
        noise_level=request.noise_level,
        expected_result_id=request.expected_result_id,
    )


@router.post("/significant-powers")
async def significant_powers(
    request: SignificantPowersRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Powers below a white-noise false-alarm threshold (classical_significances)."""
    return await asyncio.to_thread(
        service.significant_powers,
        name=request.name,
        threshold=request.threshold,
        trial_correction=request.trial_correction,
        expected_result_id=request.expected_result_id,
        max_rows=request.max_rows,
    )


@router.post("/modulation-upper-limit")
async def modulation_upper_limit(
    request: ModulationUpperLimitRequest,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Upper limit on a sinusoidal modulation in a frequency band."""
    return await asyncio.to_thread(
        service.modulation_upper_limit,
        name=request.name,
        min_freq=request.min_freq,
        max_freq=request.max_freq,
        confidence=request.confidence,
        expected_result_id=request.expected_result_id,
    )


@router.get("/")
async def list_spectra(
    service: SpectrumService = Depends(get_spectrum_service),
):
    """List all loaded spectra."""
    return await asyncio.to_thread(service.list_spectra)


@router.delete("/{name}")
async def delete_spectrum(
    name: str,
    expected_result_id: Optional[str] = None,
    service: SpectrumService = Depends(get_spectrum_service),
):
    """Delete a spectrum from state."""
    return await asyncio.to_thread(service.delete_spectrum, name, expected_result_id=expected_result_id)
