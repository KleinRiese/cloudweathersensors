
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass, SensorEntityDescription, SensorStateClass
from homeassistant.const import PERCENTAGE, UnitOfLength, UnitOfPressure, UnitOfSpeed, UnitOfTemperature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ATTRIBUTION


@dataclass(frozen=True, kw_only=True)
class NetatmoMetricDescription(SensorEntityDescription):
    source_key: str


STATION_METRICS = (
    NetatmoMetricDescription(key="pressure", translation_key="pressure", source_key="Pressure", name="Pressure", native_unit_of_measurement=UnitOfPressure.HPA, device_class=SensorDeviceClass.PRESSURE, state_class=SensorStateClass.MEASUREMENT),
    NetatmoMetricDescription(key="absolute_pressure", translation_key="absolute_pressure", source_key="AbsolutePressure", name="Absolute pressure", native_unit_of_measurement=UnitOfPressure.HPA, device_class=SensorDeviceClass.PRESSURE, state_class=SensorStateClass.MEASUREMENT),
)

MODULE_METRICS = (
    NetatmoMetricDescription(key="temperature", translation_key="temperature", source_key="Temperature", name="Temperature", native_unit_of_measurement=UnitOfTemperature.CELSIUS, device_class=SensorDeviceClass.TEMPERATURE, state_class=SensorStateClass.MEASUREMENT),
    NetatmoMetricDescription(key="humidity", translation_key="humidity", source_key="Humidity", name="Humidity", native_unit_of_measurement=PERCENTAGE, device_class=SensorDeviceClass.HUMIDITY, state_class=SensorStateClass.MEASUREMENT),
    NetatmoMetricDescription(key="wind_strength", translation_key="wind_strength", source_key="WindStrength", name="Wind strength", native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR, state_class=SensorStateClass.MEASUREMENT, icon="mdi:weather-windy"),
    NetatmoMetricDescription(key="wind_angle", translation_key="wind_angle", source_key="WindAngle", name="Wind angle", native_unit_of_measurement="°", icon="mdi:compass"),
    NetatmoMetricDescription(key="gust_strength", translation_key="gust_strength", source_key="GustStrength", name="Gust strength", native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR, state_class=SensorStateClass.MEASUREMENT, icon="mdi:weather-windy-variant"),
    NetatmoMetricDescription(key="gust_angle", translation_key="gust_angle", source_key="GustAngle", name="Gust angle", native_unit_of_measurement="°", icon="mdi:compass-rose"),
    NetatmoMetricDescription(key="rain", translation_key="rain", source_key="Rain", name="Rain", native_unit_of_measurement=UnitOfLength.MILLIMETERS, state_class=SensorStateClass.MEASUREMENT, icon="mdi:weather-rainy"),
    NetatmoMetricDescription(key="rain_1h", translation_key="rain_1h", source_key="sum_rain_1", name="Rain 1h", native_unit_of_measurement=UnitOfLength.MILLIMETERS, state_class=SensorStateClass.TOTAL, icon="mdi:weather-pouring"),
    NetatmoMetricDescription(key="rain_24h", translation_key="rain_24h", source_key="sum_rain_24", name="Rain 24h", native_unit_of_measurement=UnitOfLength.MILLIMETERS, state_class=SensorStateClass.TOTAL, icon="mdi:weather-pouring"),
)


MODULE_TYPE_NAMES = {
    "NAMain": "Station",
    "NAModule1": "Outdoor module",
    "NAModule2": "Wind gauge",
    "NAModule3": "Rain gauge",
    "NAModule4": "Indoor module",
}

# Angles are not aggregated: the mean of 350 degrees and 10 degrees is not 180.
NON_AVERAGE_KEYS = {"wind_angle", "gust_angle"}

# One device per aggregation, each device holds the values of all groups.
# Name, translation key: (aggregation, fallback name, device translation key).
AGGREGATIONS = (
    ("average", "Average", "aggregate_average"),
    ("max", "Maximum", "aggregate_max"),
    ("min", "Minimum", "aggregate_min"),
)

GROUP_TRANSLATION_KEYS = {
    "station": "group_station",
    "NAMain": "group_namain",
    "NAModule1": "group_namodule1",
    "NAModule2": "group_namodule2",
    "NAModule3": "group_namodule3",
    "NAModule4": "group_namodule4",
}


def _async_prune_stale_devices(hass: HomeAssistant, entry: ConfigEntry, known_ids: set[str]) -> None:
    """Remove devices of this entry that no sensor uses any more.

    Home Assistant keeps a device as long as its config entry exists, so old
    devices (for example one device per module before the modules moved onto
    the station device) stay in the registry with no entities.
    """
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        ids = {identifier for domain, identifier in device.identifiers if domain == DOMAIN}
        if ids & known_ids:
            continue
        registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)


def _group_label(translations: dict[str, str], group: str) -> str:
    """Return the translated name of a station or module group."""
    key = GROUP_TRANSLATION_KEYS.get(group)
    if key:
        label = translations.get(f"component.{DOMAIN}.entity.sensor.{key}.name")
        if label:
            return label
    return MODULE_TYPE_NAMES.get(group, group)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _collect_values(stations: dict, group: str, source_key: str) -> list[float]:
    """Return all values of one metric inside one group of stations or modules."""
    values: list[float] = []
    for station in stations.values():
        if group == "station":
            if station.get("reachable") is False:
                continue
            value = (station.get("dashboard_data") or {}).get(source_key)
            if _is_number(value):
                values.append(value)
            continue

        for module in station.get("modules") or []:
            if module.get("type") != group:
                continue
            if module.get("reachable") is False:
                continue
            value = (module.get("dashboard_data") or {}).get(source_key)
            if _is_number(value):
                values.append(value)

    return values


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entities = []

    stations = coordinator.data.get("stations", {})
    for station_id, station in stations.items():
        dash = station.get("dashboard_data") or {}
        station_name = station.get("station_name") or station_id
        for description in STATION_METRICS:
            if description.source_key in dash:
                entities.append(
                    NetatmoMetricSensor(
                        coordinator,
                        entry.entry_id,
                        "station",
                        station_id,
                        station_id,
                        station_name,
                        description,
                    )
                )

        for mod in station.get("modules") or []:
            mod_id = mod.get("_id")
            if not mod_id:
                continue
            mod_name = mod.get("module_name") or MODULE_TYPE_NAMES.get(mod.get("type"), mod.get("type")) or mod_id
            mdash = mod.get("dashboard_data") or {}
            for description in MODULE_METRICS:
                if description.source_key in mdash:
                    # All modules of a station live on the station device, so the
                    # translated name carries the module name to keep names unique.
                    entities.append(
                        NetatmoMetricSensor(
                            coordinator,
                            entry.entry_id,
                            "module",
                            mod_id,
                            station_id,
                            station_name,
                            replace(description, translation_key=f"{description.key}_module"),
                            {"module": mod_name},
                        )
                    )

    group_metrics = [("station", STATION_METRICS)]
    module_types = {
        module.get("type")
        for station in stations.values()
        for module in station.get("modules") or []
        if module.get("type")
    }
    for module_type in sorted(module_types):
        group_metrics.append((module_type, MODULE_METRICS))

    translations = await async_get_translations(hass, hass.config.language, "entity", {DOMAIN})

    for group, metrics in group_metrics:
        group_label = _group_label(translations, group)
        for description in metrics:
            if description.key in NON_AVERAGE_KEYS:
                continue
            if not _collect_values(stations, group, description.source_key):
                continue
            for aggregation, device_name, device_key in AGGREGATIONS:
                entities.append(
                    NetatmoAggregateSensor(
                        coordinator,
                        entry.entry_id,
                        aggregation,
                        device_name,
                        device_key,
                        group,
                        group_label,
                        description,
                    )
                )

    known_ids = set(stations) | {
        f"{entry.entry_id}_aggregate_{aggregation}" for aggregation, _, _ in AGGREGATIONS
    }
    _async_prune_stale_devices(hass, entry, known_ids)

    async_add_entities(entities)


class NetatmoMetricSensor(CoordinatorEntity, SensorEntity):
    entity_description: NetatmoMetricDescription
    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator,
        entry_id: str,
        scope: str,
        source_id: str,
        device_id: str,
        device_name: str,
        description: NetatmoMetricDescription,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._scope = scope
        self._source_id = source_id
        self._device_id = device_id
        self._device_name = device_name
        self.entity_description = description
        self._attr_unique_id = f"{entry_id}_{scope}_{source_id}_{description.key}".lower()
        if placeholders:
            self._attr_translation_placeholders = placeholders

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=self._device_name,
            manufacturer="Netatmo",
        )

    def _source(self) -> dict:
        data = self.coordinator.data or {}
        if self._scope == "station":
            return data.get("stations", {}).get(self._source_id) or {}
        return data.get("modules", {}).get(self._source_id) or {}

    @property
    def native_value(self) -> Any:
        return (self._source().get("dashboard_data") or {}).get(self.entity_description.source_key)

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return bool(self._source().get("reachable", True))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return {
            "source": "cloud_weather_sensors_api",
            "scope": self._scope,
            "source_id": self._source_id,
            "station_id": self._device_id,
        }


class NetatmoAggregateSensor(CoordinatorEntity, SensorEntity):
    """Sensor that aggregates one metric over all stations or modules of a group."""

    entity_description: NetatmoMetricDescription
    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator,
        entry_id: str,
        aggregation: str,
        device_name: str,
        device_key: str,
        group: str,
        group_label: str,
        description: NetatmoMetricDescription,
    ) -> None:
        super().__init__(coordinator)
        self._aggregation = aggregation
        self._group = group
        self._device_name = device_name
        self._device_key = device_key
        self._entry_id = entry_id
        # The aggregate devices share one name pattern with the module sensors:
        # "{module} Temperature" becomes "Outdoor module Temperature" or
        # "Outdoor module Temperatur".
        self.entity_description = replace(description, translation_key=f"{description.key}_module")
        self._attr_translation_placeholders = {"module": group_label}
        self._attr_unique_id = f"{entry_id}_{aggregation}_{group}_{description.key}".lower()

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry_id}_aggregate_{self._aggregation}")},
            name=self._device_name,
            translation_key=self._device_key,
            manufacturer="Netatmo",
            entry_type=DeviceEntryType.SERVICE,
        )

    def _values(self) -> list[float]:
        data = self.coordinator.data or {}
        return _collect_values(data.get("stations") or {}, self._group, self.entity_description.source_key)

    @property
    def native_value(self) -> Any:
        values = self._values()
        if not values:
            return None
        if self._aggregation == "max":
            return round(float(max(values)), 2)
        if self._aggregation == "min":
            return round(float(min(values)), 2)
        return round(sum(values) / len(values), 2)

    @property
    def available(self) -> bool:
        return super().available and bool(self._values())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        values = self._values()
        return {
            "source": "cloud_weather_sensors_api",
            "scope": self._aggregation,
            "group": self._group,
            "sample_count": len(values),
        }
