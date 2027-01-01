"""비정상 센서가 지역 집계·지도 판정·후보 비교에 쓰이지 않는지 검증한다."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.mareungil import area_risk
from services.decision.enums import Action
from services.pipeline import apply_engine, provider_for
from services.route.interface import DestinationPoint, RoutePoint, RouteRequest
from services.route.provider import DesignatedPointRouteProvider

BAD_PROBABILITIES = [
    pytest.param(None, id="missing"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(-0.01, id="negative"),
    pytest.param(1.01, id="above-one"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param("0.5", id="numeric-string"),
    pytest.param("invalid", id="text"),
    pytest.param({}, id="object"),
    pytest.param([], id="array"),
    pytest.param(10**400, id="huge-integer"),
]

BAD_COORDINATES = [
    pytest.param(None, id="missing"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(True, id="true"),
    pytest.param(False, id="false"),
    pytest.param("37.5", id="numeric-string"),
    pytest.param("invalid", id="text"),
    pytest.param({}, id="object"),
    pytest.param([], id="array"),
    pytest.param(10**400, id="huge-integer"),
    pytest.param(181, id="above-longitude-range"),
    pytest.param(-181, id="below-longitude-range"),
]


@pytest.fixture
def scope():
    return area_risk.load_scope()


def sensor(scope, probability=0.9):
    return {
        "id": "SYNTHETIC",
        "location": {"lat": scope["lat"], "lon": scope["lon"]},
        "horizons": {"30": {"high_level_p": probability}},
    }


def safe_points(scope):
    return [{"id": "TEST-POINT", "label": "합성 후보", "lat": scope["lat"], "lon": scope["lon"]}]


def route_request(scope, action=Action.EVACUATE):
    return RouteRequest(
        primary_action=action,
        origin=RoutePoint(lat=scope["lat"], lon=scope["lon"]),
        destination=DestinationPoint(
            id="TEST-DEST", label="합성 목적지", lat=scope["lat"], lon=scope["lon"]
        ),
        asof="2022-08-08T21:40:00+09:00",
        official={"closures": [], "confirmed_flooding": []},
    )


def solve(scope, sensors, action=Action.EVACUATE):
    return DesignatedPointRouteProvider(safe_points(scope), sensors).solve(route_request(scope, action))


@pytest.mark.parametrize("probability", BAD_PROBABILITIES)
def test_invalid_probability_is_unknown_not_low(scope, probability):
    bad = sensor(scope, probability)
    area = area_risk.compute([bad], scope)
    assert area["risk_probability"] is None
    assert area["ai_risk_level"] is None
    marked = area_risk.annotate([bad], scope)[0]
    assert marked["in_area_scope"] is True
    assert marked["exceeds_sensor_threshold"] is None
    route = solve(scope, [bad])
    assert route["status"] == "DATA_UNAVAILABLE"
    assert route["target"] is None
    assert route["route_attempted"] is False


@pytest.mark.parametrize("field", ["lat", "lon"])
@pytest.mark.parametrize("value", BAD_COORDINATES)
def test_invalid_coordinate_is_excluded_everywhere(scope, field, value):
    bad = sensor(scope)
    bad["location"][field] = value
    assert area_risk.in_scope(bad, scope) is False
    assert area_risk.compute([bad], scope)["risk_probability"] is None
    assert area_risk.annotate([bad], scope)[0]["in_area_scope"] is False
    assert solve(scope, [bad])["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("latitude", [-90.01, 90.01])
def test_latitude_range_is_stricter_than_longitude(scope, latitude):
    bad = sensor(scope)
    bad["location"]["lat"] = latitude
    assert area_risk.in_scope(bad, scope) is False
    assert solve(scope, [bad])["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("location", [None, [], "bad", 1, {"lat": 0}, {}])
def test_malformed_location_does_not_crash(scope, location):
    bad = sensor(scope)
    bad["location"] = location
    assert area_risk.in_scope(bad, scope) is False
    assert area_risk.compute([bad], scope)["risk_probability"] is None
    assert area_risk.annotate([bad], scope)[0]["in_area_scope"] is False
    assert solve(scope, [bad])["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("horizons", [None, [], "bad", 1, {"30": None}, {"30": []}, {"30": "bad"}, {}])
def test_malformed_horizons_do_not_crash_or_become_low(scope, horizons):
    bad = sensor(scope)
    bad["horizons"] = horizons
    assert area_risk.compute([bad], scope)["ai_risk_level"] is None
    assert area_risk.annotate([bad], scope)[0]["exceeds_sensor_threshold"] is None
    assert solve(scope, [bad])["status"] == "DATA_UNAVAILABLE"


@pytest.mark.parametrize("bad", [None, [], "bad", 1])
def test_non_record_entries_cannot_disrupt_valid_sensors(scope, bad):
    valid = sensor(scope)
    assert area_risk.compute([bad, valid], scope) == area_risk.compute([valid], scope)
    assert area_risk.annotate([bad, valid], scope) == area_risk.annotate([valid], scope)
    assert solve(scope, [bad, valid]) == solve(scope, [valid])


@pytest.mark.parametrize("probability", BAD_PROBABILITIES)
def test_invalid_probability_does_not_dilute_valid_high_sensor(scope, probability):
    sensors = [sensor(scope), sensor(scope, probability)]
    assert area_risk.compute(sensors, scope)["risk_probability"] == 1.0
    marked = area_risk.annotate(sensors, scope)
    judged = [s for s in marked if s["in_area_scope"] and s["exceeds_sensor_threshold"] is not None]
    assert len(judged) == 1
    assert judged[0]["exceeds_sensor_threshold"] is True


@pytest.mark.parametrize("probability,over", [(0, False), (0.3299, False), (0.33, True), (1, True)])
def test_probability_endpoints_and_existing_threshold_are_preserved(scope, probability, over):
    item = sensor(scope, probability)
    assert area_risk.annotate([item], scope)[0]["exceeds_sensor_threshold"] is over
    assert area_risk.compute([item], scope)["risk_probability"] == float(over)
    assert solve(scope, [item])["status"] == "FALLBACK_CANDIDATE"


@pytest.mark.parametrize("latitude,longitude", [(-90, -180), (90, 180), (0, 0)])
def test_valid_coordinate_boundaries_are_not_rejected(scope, latitude, longitude):
    item = sensor(scope)
    item["location"] = {"lat": latitude, "lon": longitude}
    assert isinstance(area_risk.in_scope(item, scope), bool)
    assert solve(scope, [item])["status"] == "FALLBACK_CANDIDATE"


def test_invalid_negative_probability_cannot_win_candidate_comparison(scope):
    points = safe_points(scope)
    points.append({**points[0], "id": "TEST-OTHER", "lat": scope["lat"] + 0.001})
    high = sensor(scope, 0.9)
    low = sensor(scope, 0.1)
    low["location"]["lat"] += 0.001
    invalid = sensor(scope, -1)
    expected = DesignatedPointRouteProvider(points, [high, low]).solve(route_request(scope))
    assert expected["target"]["id"] == "TEST-OTHER"
    # 앞에 둔 비정상 센서가 가까운 후보의 위험을 -1 로 만들던 경로를 재현한다.
    actual = DesignatedPointRouteProvider(points, [invalid, high, low]).solve(route_request(scope))
    assert actual == expected


def test_move_policy_does_not_start_requiring_sensors(scope):
    assert solve(scope, [sensor(scope, float("nan"))], Action.MOVE)["status"] == "FALLBACK_CANDIDATE"


def test_validation_does_not_mutate_inputs(scope):
    items = [sensor(scope), sensor(scope, float("nan"))]
    before = json.dumps(items, sort_keys=True)
    area_risk.compute(items, scope)
    area_risk.annotate(items, scope)
    solve(scope, items)
    assert json.dumps(items, sort_keys=True) == before


def test_shared_runtime_pipeline_keeps_primary_action_when_sensor_data_is_unavailable(scope):
    # API 와 픽스처 생성기가 실제로 호출하는 같은 배선을 검사한다.
    from api.main import _safe_points, _scenarios

    body = copy.deepcopy(_scenarios["DS-S1"])
    body["decision"]["user_state"]["context"] = "OUTDOOR"
    body["risk"]["area_risk"]["ai_risk_level"] = "HIGH"
    body["risk"]["sensors"] = [sensor(scope, -1)]
    provider = provider_for(body, _safe_points, {})
    result = apply_engine(body, [], provider)
    assert result["route"]["status"] == "DATA_UNAVAILABLE"
    assert result["decision"]["primary_action"] == "EVACUATE"
    assert result["decision"]["action"] == "EVACUATE"
    assert result["route"]["target"] is None


@pytest.mark.parametrize("script,args", [("refresh_area_risk.py", []), ("build_safe_points.py", ["--check"])])
def test_standalone_scripts_find_shared_validation_outside_repo_cwd(tmp_path, script, args):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / script), *args],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
