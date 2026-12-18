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
