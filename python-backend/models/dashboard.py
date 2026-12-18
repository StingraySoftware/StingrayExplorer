"""Portable analysis choices, deliberately separate from local observation IDs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .event_selection import EventSelection


class DashboardModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Settings(DashboardModel):
    dt: float = Field(gt=0)
    segment_size: float | None = Field(default=None, gt=0)
    norm: Literal["leahy", "frac", "abs", "none"] = "leahy"
    selection: EventSelection | None = None


class Layout(DashboardModel):
    columns: int = Field(ge=1, le=2)


Panel = Literal["lightcurve", "power", "averaged_power"]


class DashboardConfig(DashboardModel):
    version: int = Field(ge=1, le=1)
    panels: list[Panel] = Field(min_length=1, max_length=3)
    analysis: Settings
    layout: Layout

    @model_validator(mode="after")
    def check_panels(self):
        if len(set(self.panels)) != len(self.panels):
            raise ValueError("Choose each panel at most once")
        if "averaged_power" in self.panels:
            size = self.analysis.segment_size
            if size is None or size / self.analysis.dt < 3:
                raise ValueError(
                    "Averaged power requires a segment of at least three bins"
                )
        return self


class Observation(DashboardModel):
    name: str = Field(min_length=1, max_length=512)
    dataset_id: str = Field(min_length=1, max_length=128)


class DashboardRun(DashboardModel):
    config: DashboardConfig
    observations: list[Observation] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def distinct_observations(self):
        if len({item.name for item in self.observations}) != len(self.observations):
            raise ValueError("Choose each observation at most once")
        return self


class ReportRow(Observation):
    error: str | None = None
    panels: dict[Panel, dict] | None = None


class DashboardReport(DashboardModel):
    result_id: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    backend_session_id: str = Field(min_length=1)
    config: DashboardConfig
    observations: list[ReportRow] = Field(min_length=1, max_length=8)
    failures: int = Field(ge=0)

    @model_validator(mode="after")
    def check_results(self):
        failed = 0
        for row in self.observations:
            if row.error and row.panels is None:
                failed += len(self.config.panels)
                continue
            if (
                row.error is not None
                or not row.panels
                or list(row.panels) != self.config.panels
            ):
                raise ValueError("Invalid dashboard panel list")
            for key, panel in row.panels.items():
                if panel.get("error") and "data" not in panel:
                    failed += 1
                    continue
                data = panel.get("data")
                if not isinstance(data, dict) or "error" in panel:
                    raise ValueError("Invalid dashboard panel")
                sources = data.get("inputs")
                if (
                    not isinstance(sources, list)
                    or len(sources) != 1
                    or not isinstance(sources[0], dict)
                    or sources[0].get("dataset_id") != row.dataset_id
                    or sources[0].get("name") != row.name
                    or data.get("backend_session_id") != self.backend_session_id
                ):
                    raise ValueError("Dashboard source identity mismatch")
                x, y = ("time", "counts") if key == "lightcurve" else ("freq", "power")
                if (
                    not isinstance(data.get(x), list)
                    or not data[x]
                    or not isinstance(data.get(y), list)
                    or len(data[x]) != len(data[y])
                ):
                    raise ValueError("Unaligned dashboard arrays")
        if failed != self.failures:
            raise ValueError("Dashboard failure count mismatch")
        return self
