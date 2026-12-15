"""技能输入与产物契约；草稿允许缺参，执行前调用 validate_complete。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, field_validator, model_validator

VEHICLE_CLASSES = {"passenger", "bus", "truck", "bicycle", "pedestrian"}


def validate_bbox(box: list[float]) -> list[float]:
    if len(box) != 4 or not all(math.isfinite(v) for v in box):
        raise ValueError("bbox 必须是四个有限数值 [west, south, east, north]")
    west, south, east, north = box
    if not (-180 <= west < east <= 180 and -90 < south < north < 90):
        raise ValueError("bbox 经纬度越界、顺序错误或跨越日期变更线")
    area = 6371.0088**2 * math.radians(east - west) * (
        math.sin(math.radians(north)) - math.sin(math.radians(south))
    )
    if not math.isfinite(area) or area <= 0:
        raise ValueError("bbox 必须具有有限且大于零的面积")
    return box


class RealNetworkParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    area_mode: Literal["place_radius", "place_area", "coordinate_radius", "bbox", "polygon", "od_extent", "taz_extent"] = "place_radius"
    location: str | None = Field(default=None, max_length=300)
    radius_km: StrictFloat | None = Field(default=None, gt=0)
    center_lon: StrictFloat | None = Field(default=None, ge=-180, le=180)
    center_lat: StrictFloat | None = Field(default=None, gt=-90, lt=90)
    bbox: list[StrictFloat] | None = None
    upload_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    zone_ids: list[str] | None = Field(default=None, max_length=500)
    vehicle_classes: list[str] = Field(default_factory=lambda: ["passenger"])
    tls_type: Literal["static", "actuated"] = "static"
    include_pedestrians: StrictBool = False
    network_name: str | None = Field(default=None, max_length=80)

    @model_validator(mode='before')
    @classmethod
    def migrate_background_flag(cls,value):
        # Existing durable requests may contain the retired flag. Both values now
        # mean the mandatory background pipeline; it is not a collectable field.
        if isinstance(value,dict) and 'include_background' in value:
            value=dict(value)
            if type(value.pop('include_background')) is not bool:raise ValueError('Invalid legacy background flag')
        return value

    @field_validator("area_mode", "tls_type", mode="before")
    @classmethod
    def normalize_choice(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("location", "network_name", mode="before")
    @classmethod
    def normalize_text(cls, value: Any) -> Any:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("network_name")
    @classmethod
    def safe_network_name(cls, value: str | None) -> str | None:
        if value is not None:
            if not re.fullmatch(r"[\w-]+", value, flags=re.UNICODE):
                raise ValueError("network_name 只能包含字母、数字、下划线、连字符")
            if value.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}:
                raise ValueError("network_name 不能使用 Windows 保留设备名")
        return value

    @field_validator("bbox")
    @classmethod
    def bounded_bbox(cls, value: list[float] | None) -> list[float] | None:
        return validate_bbox(value) if value is not None else None

    @field_validator("vehicle_classes", mode="before")
    @classmethod
    def normalize_classes(cls, value: Any) -> list[str]:
        if not isinstance(value, list) or not value:
            raise ValueError("vehicle_classes 必须为非空列表")
        if any(not isinstance(v, str) for v in value):
            raise ValueError("vehicle_classes 只能包含字符串")
        classes = list(dict.fromkeys(v.strip().lower() for v in value))
        if not set(classes) <= VEHICLE_CLASSES:
            raise ValueError("vehicle_classes 仅支持 passenger/bus/truck/bicycle/pedestrian")
        return classes

    @model_validator(mode="after")
    def reject_conflicts(self) -> RealNetworkParameters:
        if self.area_mode in {"bbox", "polygon", "od_extent", "taz_extent"}:
            conflicts = [n for n in ("location", "radius_km", "center_lon", "center_lat") if getattr(self, n) is not None]
        elif self.area_mode == "place_area":
            conflicts = [n for n in ("radius_km", "center_lon", "center_lat") if getattr(self, n) is not None]
        elif self.area_mode == "place_radius":
            conflicts = [n for n in ("bbox", "center_lon", "center_lat") if getattr(self, n) is not None]
        else:
            conflicts = [n for n in ("bbox", "location") if getattr(self, n) is not None]
        if conflicts:
            raise ValueError(f"{self.area_mode} 模式不能同时指定：{', '.join(conflicts)}")
        if self.area_mode == "coordinate_radius" and not self.required_missing():
            self.resolved_bbox()
        return self

    def required_missing(self) -> list[str]:
        names = {"place_radius": ("location", "radius_km"), "place_area": ("location",), "coordinate_radius": (
            "center_lon", "center_lat", "radius_km"), "bbox": ("bbox",),
            "polygon": ("bbox",), "od_extent": ("bbox",), "taz_extent": ("bbox",)}[self.area_mode]
        return [name for name in names if getattr(self, name) is None]

    def validate_complete(self) -> None:
        missing = self.required_missing()
        if missing:
            raise ValueError("生成真实路网还缺少参数：" + ", ".join(missing))

    def resolved_bbox(self, lon: float | None = None, lat: float | None = None) -> list[float]:
        self.validate_complete()
        if self.area_mode in {"bbox", "polygon", "od_extent", "taz_extent"}:
            return validate_bbox(list(self.bbox))
        if self.area_mode == "place_area":
            if self.bbox is not None:
                return validate_bbox(list(self.bbox))
            raise ValueError("place_area 必须先解析 Nominatim 区域边界")
        lon = self.center_lon if lon is None else lon
        lat = self.center_lat if lat is None else lat
        if lon is None or lat is None or not math.isfinite(lon) or not math.isfinite(lat):
            raise ValueError("需要有效的地理编码中心坐标")
        delta_lat = math.degrees(self.radius_km / 6371.0088)
        delta_lon = delta_lat / math.cos(math.radians(lat))
        validate_bbox([lon - delta_lon, lat - delta_lat, lon + delta_lon, lat + delta_lat])
        return [lon - delta_lon, lat - delta_lat, lon + delta_lon, lat + delta_lat]

    def summary(self) -> str:
        if self.area_mode in {"bbox", "polygon", "od_extent", "taz_extent"}:
            area = f"边界 {self.bbox}" if self.bbox else "边界待补充"
            if self.area_mode != "bbox":
                area = f"{self.area_mode} 外包矩形 {self.bbox}（不表示精确裁剪）"
        elif self.area_mode == "place_area":
            area = f"地点区域 {self.location or '待补充'}（Nominatim 区域边界 {self.bbox or '待解析'}）"
        elif self.area_mode == "place_radius":
            area = f"地点 {self.location or '待补充'}，半径 {self.radius_km if self.radius_km is not None else '待补充'} km"
        else:
            area = f"中心 ({self.center_lon}, {self.center_lat})，半径 {self.radius_km} km"
        return f"真实路网：{area}；车辆 {', '.join(self.vehicle_classes)}；信号灯 {self.tls_type}；人行道{'启用' if self.include_pedestrians else '关闭'}"


class SimplifiedNetworkParameters(BaseModel):
    """Business grid inputs; absent fields remain collectable drafts."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    nx: StrictInt | None = Field(default=None, ge=2, le=100)
    ny: StrictInt | None = Field(default=None, ge=2, le=100)
    road_length_m: StrictFloat | None = Field(default=None, gt=0, le=10000)
    lanes: StrictInt | None = Field(default=None, ge=1, le=10)

    @model_validator(mode="after")
    def resource_bounds(self):
        if self.nx is not None and self.ny is not None and self.nx * self.ny > 2500:
            raise ValueError("网格节点数不能超过 2500")
        if self.road_length_m is not None and any(value is not None and
                (value - 1) * self.road_length_m > 100000 for value in (self.nx, self.ny)):
            raise ValueError("网格单轴范围不能超过 100 km")
        return self

    def required_missing(self) -> list[str]:
        return [name for name in ("nx", "ny", "road_length_m", "lanes") if getattr(self, name) is None]

    def validate_complete(self) -> None:
        if missing := self.required_missing():
            raise ValueError("生成简化路网还缺少参数：" + ", ".join(missing))

    def summary(self) -> str:
        return f"简化双向网格：{self.nx} × {self.ny} 个路口，相邻路口距离 {self.road_length_m} m，每方向 {self.lanes} 车道"


@dataclass(frozen=True)
class SkillResult:
    artifacts: dict[str, Path]
    metadata: dict[str, Any] = field(default_factory=dict)
