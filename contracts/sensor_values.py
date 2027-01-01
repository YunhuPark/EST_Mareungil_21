"""센서 소비자가 공유하는 순수 값 검증. 임계값이나 위험 정책은 정하지 않는다.

JSON 숫자만 허용한다. 문자열·불리언을 숫자로 바꾸거나 범위 밖 값을 보정하면
결측 자료를 실제 관측값처럼 쓰게 되므로, 사용할 수 없는 값은 None 으로 돌려준다.
"""

from __future__ import annotations

import math


def _bounded_number(value: object, lower: float, upper: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # 범위를 먼저 검사해 매우 큰 정수도 float 변환의 OverflowError 없이 거부한다.
    if not lower <= value <= upper or not math.isfinite(value):
        return None
    return float(value)


def sensor_coordinates(sensor: object) -> tuple[float, float] | None:
    """유한하고 위경도 범위 안에 있는 좌표 쌍만 반환한다."""
    if not isinstance(sensor, dict):
        return None
    location = sensor.get("location")
    if not isinstance(location, dict):
        return None
    lat = _bounded_number(location.get("lat"), -90, 90)
    lon = _bounded_number(location.get("lon"), -180, 180)
    if lat is None or lon is None:
        return None
    return lat, lon


def sensor_probability(sensor: object, horizon: int) -> float | None:
    """요청한 예측 지평의 확률이 유한한 0~1 숫자일 때만 반환한다."""
    if not isinstance(sensor, dict):
        return None
    horizons = sensor.get("horizons")
    if not isinstance(horizons, dict):
        return None
    prediction = horizons.get(str(horizon))
    if not isinstance(prediction, dict):
        return None
    return _bounded_number(prediction.get("high_level_p"), 0, 1)
