"""Weather presets for VTLAS-style co-simulation videos.

Each preset returns a dict that can be splatted into ``carla.WeatherParameters``.
Tuned to highlight winter-driving relevant conditions for the
M-TRAIL VTLAS platform: https://mtrail.umd.edu/applications/vtlas
"""

from __future__ import annotations

from typing import Dict


# Note: CARLA 0.9.15 has no native snow particle system. We approximate snow
# weather visually with high cloudiness, dense fog, low warm sun, slick (wet)
# pavement, and bluish scattering. For RGB-camera based perception/safety
# evaluation this gets reasonably close to "snowy daylight" conditions.

WEATHER_PRESETS: Dict[str, Dict[str, float]] = {
    "clear_noon": dict(
        cloudiness=10.0, precipitation=0.0, precipitation_deposits=0.0,
        wind_intensity=10.0, sun_azimuth_angle=45.0, sun_altitude_angle=70.0,
        fog_density=2.0, fog_distance=0.0, fog_falloff=0.2,
        wetness=0.0,
    ),
    "cloudy_noon": dict(
        cloudiness=80.0, precipitation=0.0, precipitation_deposits=0.0,
        wind_intensity=20.0, sun_azimuth_angle=45.0, sun_altitude_angle=60.0,
        fog_density=10.0, fog_distance=10.0, fog_falloff=0.3,
        wetness=10.0,
    ),
    "light_rain": dict(
        cloudiness=70.0, precipitation=35.0, precipitation_deposits=30.0,
        wind_intensity=30.0, sun_azimuth_angle=45.0, sun_altitude_angle=45.0,
        fog_density=10.0, fog_distance=20.0, fog_falloff=0.4,
        wetness=50.0,
    ),
    "heavy_rain": dict(
        cloudiness=95.0, precipitation=85.0, precipitation_deposits=80.0,
        wind_intensity=70.0, sun_azimuth_angle=45.0, sun_altitude_angle=20.0,
        fog_density=30.0, fog_distance=10.0, fog_falloff=1.0,
        wetness=90.0,
    ),
    "dense_fog": dict(
        cloudiness=90.0, precipitation=0.0, precipitation_deposits=20.0,
        wind_intensity=10.0, sun_azimuth_angle=45.0, sun_altitude_angle=30.0,
        fog_density=85.0, fog_distance=5.0, fog_falloff=2.0,
        wetness=20.0,
    ),
    "snow_like": dict(
        cloudiness=95.0, precipitation=20.0, precipitation_deposits=80.0,
        wind_intensity=70.0, sun_azimuth_angle=180.0, sun_altitude_angle=15.0,
        fog_density=70.0, fog_distance=15.0, fog_falloff=1.0,
        wetness=80.0,
    ),
    "sunset_dust": dict(
        cloudiness=40.0, precipitation=0.0, precipitation_deposits=0.0,
        wind_intensity=80.0, sun_azimuth_angle=270.0, sun_altitude_angle=8.0,
        fog_density=25.0, fog_distance=20.0, fog_falloff=0.6,
        wetness=0.0,
    ),
    "night_clear": dict(
        cloudiness=15.0, precipitation=0.0, precipitation_deposits=0.0,
        wind_intensity=10.0, sun_azimuth_angle=270.0, sun_altitude_angle=-25.0,
        fog_density=5.0, fog_distance=0.0, fog_falloff=0.3,
        wetness=0.0,
    ),
}


def get(name: str) -> Dict[str, float]:
    if name not in WEATHER_PRESETS:
        raise KeyError(
            f"Unknown weather preset '{name}'. "
            f"Available: {sorted(WEATHER_PRESETS)}"
        )
    return dict(WEATHER_PRESETS[name])
