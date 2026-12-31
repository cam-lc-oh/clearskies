from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from datetime import datetime, timedelta, timezone
import random
import math
import time
import asyncio
from pydantic import BaseModel
from typing import List, Dict, Optional, Any
from collections import defaultdict
import uvicorn
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

from tenacity import (
    retry,
    stop_after_delay,
    wait_exponential,
    retry_if_exception_type,
    stop_after_attempt,
)

#Loading Env Variables
from dotenv import load_dotenv
import os
import time as time_module
import csv
import io
from fastapi.responses import StreamingResponse
from fastapi.middleware.gzip import GZipMiddleware
load_dotenv()


# ----------------------------------------
# Firebase Integration for Real Time Notifications (optional)
# ----------------------------------------
import firebase_admin
from firebase_admin import credentials, firestore
import json as _json

db = None
try:
    _firebase_json = os.getenv("FIREBASE_CREDENTIALS_JSON")
    if _firebase_json:
        cred = credentials.Certificate(_json.loads(_firebase_json))
    elif os.path.exists("firebase-credentials-new.json"):
        cred = credentials.Certificate("firebase-credentials-new.json")
    else:
        cred = None
    if cred is not None:
        firebase_admin.initialize_app(cred)
        db = firestore.client()
    else:
        print("[firebase] No credentials provided. Email subscriber features disabled.")
except Exception as _e:
    print(f"[firebase] Init failed, continuing without Firebase: {_e}")
    db = None

def get_subscriber_emails():
    if db is None:
        return []
    emails_ref = db.collection("emails")
    docs = emails_ref.stream()
    return [doc.to_dict().get("email") for doc in docs]

# ----------------------------------------
# Google Sheets sensor list (source of truth for which monitors show on the map)
# ----------------------------------------
from google.oauth2 import service_account as _service_account
from googleapiclient.discovery import build as _gbuild

_SHEETS_CACHE: Dict[str, Any] = {"data": None, "ts": 0.0}
_SHEETS_CACHE_TTL = 300  # seconds

def _load_sheets_credentials():
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not raw:
        return None
    try:
        info = _json.loads(raw)
        return _service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"]
        )
    except Exception as e:
        print(f"[sheets] Could not parse service account JSON: {e}")
        return None

def get_allowed_sensors() -> Dict[str, Dict[str, Optional[str]]]:
    """
    Return {sensor_id: {region, nickname}} for sensors marked Active in the sheet.
    Empty dict if sheet isn't configured (backend falls back to bbox-only behavior).
    Results cached for _SHEETS_CACHE_TTL seconds.
    """
    now = time.time()
    if _SHEETS_CACHE["data"] is not None and (now - _SHEETS_CACHE["ts"]) < _SHEETS_CACHE_TTL:
        return _SHEETS_CACHE["data"]

    sheet_id = os.getenv("SENSORS_SHEET_ID")
    if not sheet_id:
        print("[sheets] SENSORS_SHEET_ID not set. Showing all bbox sensors.")
        return {}
    creds = _load_sheets_credentials()
    if creds is None:
        print("[sheets] No service account credentials. Showing all bbox sensors.")
        return {}

    try:
        service = _gbuild("sheets", "v4", credentials=creds, cache_discovery=False)
        result = service.spreadsheets().values().get(
            spreadsheetId=sheet_id,
            range="A1:D500",
        ).execute()
        rows = result.get("values", [])
        if not rows:
            return {}
        header = [h.strip().lower() for h in rows[0]]
        # Keyed by nickname (lowercased) because simpleaq exposes the
        # human-readable name field, not the sheet's numeric ID column.
        allowed: Dict[str, Dict[str, Optional[str]]] = {}
        for row in rows[1:]:
            padded = row + [""] * (len(header) - len(row))
            entry = dict(zip(header, padded))
            if str(entry.get("active", "")).strip().upper() not in ("TRUE", "YES", "1"):
                continue
            nickname = str(entry.get("nickname", "")).strip()
            if not nickname:
                continue
            allowed[nickname.lower()] = {
                "region": (str(entry.get("region", "")).strip() or None),
                "nickname": nickname,
                "sheet_id": (str(entry.get("id", "")).strip() or None),
            }
        _SHEETS_CACHE["data"] = allowed
        _SHEETS_CACHE["ts"] = now
        print(f"[sheets] Loaded {len(allowed)} active sensors from sheet")
        return allowed
    except Exception as e:
        print(f"[sheets] Failed to fetch sheet: {e}")
        return _SHEETS_CACHE.get("data") or {}

###
def load_prev_safe_ids():
    try:
        with open("prev_safe_ids.txt", "r") as f:
            return set(f.read().splitlines())
    except:
        return set()

def save_prev_safe_ids(ids: set):
    with open("prev_safe_ids.txt", "w") as f:
        f.write("\n".join(ids))

#previously_safe_ids = load_prev_safe_ids() #Global Variable for trigger logic

# ----------------------------------------
# In-Memory Cache with TTL
# ----------------------------------------

class DataCache:
    """Simple in-memory cache with TTL."""
    def __init__(self):
        self._store: Dict[str, tuple] = {}

    def get(self, key: str, max_age: float = 300):
        if key in self._store:
            data, timestamp = self._store[key]
            return data
        return None

    def is_fresh(self, key: str, max_age: float = 300) -> bool:
        if key in self._store:
            _, timestamp = self._store[key]
            return time_module.time() - timestamp < max_age
        return False

    def set(self, key: str, data):
        self._store[key] = (data, time_module.time())

cache = DataCache()
HIST_INFLIGHT: Dict[str, "asyncio.Task"] = {}

# ----------------------------------------
# AQI Utility Functions (from aqiUtils.ts)
# Gowrish lovemen
# ----------------------------------------


# PM2.5 AQI breakpoints (US EPA, 2024 revision; 24-hour average, ug/m3).
# aqi_lo / aqi_hi make the per-category AQI range explicit so interpolation
# is correct across all categories (the old code assumed every category
# spanned 50 AQI points, which under-reported Very Unhealthy and Hazardous
# readings where the categories actually span 100 and 200 points).
AQI_BREAKPOINTS = [
    {"min": 0.0,   "max": 9.0,   "aqi_lo": 0,   "aqi_hi": 50,  "category": "Good",                           "color": "#4ade80"},
    {"min": 9.1,   "max": 35.4,  "aqi_lo": 51,  "aqi_hi": 100, "category": "Moderate",                       "color": "#facc15"},
    {"min": 35.5,  "max": 55.4,  "aqi_lo": 101, "aqi_hi": 150, "category": "Unhealthy for Sensitive Groups", "color": "#fb923c"},
    {"min": 55.5,  "max": 125.4, "aqi_lo": 151, "aqi_hi": 200, "category": "Unhealthy",                      "color": "#f87171"},
    {"min": 125.5, "max": 225.4, "aqi_lo": 201, "aqi_hi": 300, "category": "Very Unhealthy",                 "color": "#c084fc"},
    {"min": 225.5, "max": 500.4, "aqi_lo": 301, "aqi_hi": 500, "category": "Hazardous",                      "color": "#7f1d1d"},
]


DATA_VAL_DICT = {
    "pm2.5": "pm2.5_ug_m3",
    "pm10": "pm10.0_ug_m3",
    "pm4": "pm4.0_ug_m3",
    "pm1": "pm1.0_ug_m3",
    "temperature": "temperature_C",
    "humidity": "relative_humidity_pct",
    "pressure": "pressure_hPa",
    "voc": "voc_index",
    "nox": "nox_index",
    # These SimpleAQ fields always come back empty today; left in place so
    # the frontend can request them without erroring. Remove once their
    # device catalog starts reporting molecular concentrations.
    "NO2": "NO2_concentration_ppm",
    "O3": "O3_concentration_ppm",
    "SO2": "SO2_concentration_ppm",
}


# Older SimpleAQ firmware wrote some fields under different names. Devices on
# that firmware (e.g. "Tracee") report humidity as humidity_percent, while
# current firmware (SEN5X/SEN6X/BME688/SCD4X drivers) writes
# relative_humidity_pct. Query every name and merge so both kinds report data.
LEGACY_FIELD_NAMES: Dict[str, List[str]] = {
    "relative_humidity_pct": ["humidity_percent"],
}


def field_variants(api_field: str) -> List[str]:
    return [api_field] + LEGACY_FIELD_NAMES.get(api_field, [])


def simpleaq_now() -> str:
    """Current time in the UTC format SimpleAQ's getgraphdata expects.
    A naive local timestamp gets read as UTC, which shifts the "latest hour"
    window by the server's UTC offset on any non-UTC machine."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Licking County, Ohio. Daily charts and streaks group readings by local
# calendar day, not UTC (a UTC "day" here runs 7 PM to 7 PM).
LOCAL_TZ = ZoneInfo("America/New_York")

NOWCAST_HOURS = 12


def nowcast(hourly: List[Optional[float]]) -> Optional[float]:
    """EPA NowCast for PM2.5. hourly[0] is the most recent hour's average,
    hourly[i] the average i hours before it; None marks a missing hour.

    Method from EPA's Technical Assistance Document for the Reporting of Daily
    Air Quality (AQI) and the EPA NowCast fact sheet:
      weight w* = 1 - (max - min) / max over the 12 hours, floored at 0.5
      NowCast = sum(w^i * c_i) / sum(w^i) over the hours that have data
      requires at least 2 of the 3 most recent hours.
    """
    if sum(v is not None for v in hourly[:3]) < 2:
        return None
    present = [v for v in hourly if v is not None]
    c_max, c_min = max(present), min(present)
    if c_max <= 0:
        return 0.0
    w = max(1 - (c_max - c_min) / c_max, 0.5)
    num = sum(w ** i * c for i, c in enumerate(hourly) if c is not None)
    den = sum(w ** i for i, c in enumerate(hourly) if c is not None)
    return num / den


INVERSE_DATA_VAL_DICT = {v: k for k, v in DATA_VAL_DICT.items()}
for _canonical, _legacy in LEGACY_FIELD_NAMES.items():
    for _name in _legacy:
        INVERSE_DATA_VAL_DICT[_name] = INVERSE_DATA_VAL_DICT[_canonical]




# Adjust these retry parameters as you like
@retry(
    stop=stop_after_attempt(1),              # give up after 30s
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=(
        retry_if_exception_type(httpx.RequestError) |
        retry_if_exception_type(httpx.HTTPStatusError)
    ),
)




def calculate_aqi(pm25: float) -> int:
    """EPA AQI for PM2.5 using 2024 breakpoints.

    Concentration is truncated to one decimal (per 40 CFR Appendix G),
    then linearly interpolated inside the matching category.
    """
    if pm25 is None or pm25 < 0:
        return 0
    c = int(pm25 * 10) / 10.0
    for bp in AQI_BREAKPOINTS:
        if c <= bp["max"]:
            span_aqi = bp["aqi_hi"] - bp["aqi_lo"]
            span_c = bp["max"] - bp["min"]
            if span_c <= 0:
                return bp["aqi_lo"]
            return round(span_aqi / span_c * (c - bp["min"]) + bp["aqi_lo"])
    return 500


def get_aqi_category(pm25: float) -> dict:
    if pm25 is None or pm25 < 0:
        return {"category": "Good", "color": AQI_BREAKPOINTS[0]["color"]}
    for bp in AQI_BREAKPOINTS:
        if pm25 <= bp["max"]:
            return {"category": bp["category"], "color": bp["color"]}
    return {"category": "Hazardous", "color": AQI_BREAKPOINTS[-1]["color"]}


def get_health_recommendations(category: str) -> str:
    """Actionable guidance per AQI category (aligned with EPA AirNow advice)."""
    if category == "Good":
        return "Air quality is satisfactory. No restrictions on outdoor activity."
    elif category == "Moderate":
        return ("Unusually sensitive individuals should consider reducing prolonged or "
                "heavy outdoor exertion.")
    elif category == "Unhealthy for Sensitive Groups":
        return ("People with heart or lung disease, older adults, children, and teens "
                "should reduce prolonged or heavy outdoor exertion.")
    elif category == "Unhealthy":
        return ("Everyone should reduce prolonged or heavy outdoor exertion. Sensitive "
                "groups should avoid it entirely.")
    elif category == "Very Unhealthy":
        return ("Everyone should avoid prolonged or heavy outdoor exertion; sensitive "
                "groups should remain indoors and keep activity levels low.")
    elif category == "Hazardous":
        return ("Health emergency: everyone should remain indoors with windows closed "
                "and avoid all outdoor physical activity.")
    else:
        return "Air quality information is currently unavailable."


def format_pm25(pm25: float) -> str:
    return f"{pm25:.1f}"




def fetch_latest_utc_epoch(sensor_id: str) -> int:
    url = f"https://www.simpleaq.org/api/getmostrecentdevicepoint?id={sensor_id}"
    try:
        response = httpx.get(url, timeout=5.0)
        response.raise_for_status()
        data = response.json()
        if data.get("found"):
            dt = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))
            return int(dt.timestamp() * 1000)
    except Exception as e:
        print("Error fetching latest UTC epoch:", e)
    return int(datetime.now(timezone.utc).timestamp() * 1000)






# ----------------------------------------
# Pydantic Models for API Data
# ----------------------------------------


class Location(BaseModel):
    lat: float
    lng: float


class AQICategory(BaseModel):
    category: str
    color: str


class Sensor(BaseModel):
    id: str
    name: str
    location: Location
    pm25: float
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    lastUpdated: Optional[datetime] = None
    pressure: Optional[float] = None
    aqi: Optional[float] = None
    aqiCategory: Optional[AQICategory] = None
    region: Optional[str] = None
    nickname: Optional[str] = None
    pm1: Optional[float] = None
    vocIndex: Optional[float] = None
    noxIndex: Optional[float] = None
    # pm25 above is the NowCast concentration the AQI is computed from (EPA's
    # real-time method). pm25Latest is the single most recent raw reading.
    pm25Latest: Optional[float] = None
    aqiMethod: Optional[str] = None  # "nowcast", or "instant" without enough history
    trend: Optional[str] = None      # "rising" | "falling" | "steady", last ~30 min


class HistoricalDataPoint(BaseModel):
    timestamp: datetime
    metric: Optional[float] = None


class HourlyDataPoint(BaseModel):
    time: datetime
    metric: Optional[float] = None






# ----------------------------------------
# Global Data Store
# ----------------------------------------


DATA = {
    "sensors": [],
    "historical": {},
    "hourly": [],
    "statistics": {},
    "readings_12h": 0,
    "not_reporting": [],
    "sensor_hourly": {},
}

# In-memory PM2.5 readings per sensor for the last 24 hours, keyed by
# timestamp (naive UTC). Filled with 24h on first sight of a sensor, then
# topped up each refresh with only the readings since the newest one held.
PM25_BUFFER: Dict[str, Dict[datetime, float]] = {}
BUFFER_HOURS = 24

# Same 24h buffer for the other chartable fields: field -> sensor -> readings.
# The refresh fetches their last hour anyway (for the latest value); the first
# 24h per sensor is backfilled once in the background (BACKFILLED).
EXTRA_BUFFER_FIELDS = ["temperature_C", "relative_humidity_pct", "pressure_hPa",
                       "pm1.0_ug_m3", "voc_index", "nox_index"]
FIELD_BUFFERS: Dict[str, Dict[str, Dict[datetime, float]]] = {f: {} for f in EXTRA_BUFFER_FIELDS}
BACKFILLED: set = set()  # (sensor_id, field)


def _merge_readings(buf: Dict[datetime, float], values, times, cutoff: datetime) -> None:
    for v, t in zip(values, times):
        ts = _parse_ts(t)
        if ts is None or ts < cutoff:
            continue
        try:
            buf[ts] = float(v)
        except (TypeError, ValueError):
            continue
    for ts in [ts for ts in buf if ts < cutoff]:
        del buf[ts]


def _hourly_from_buffer(buf: Dict[datetime, float], metric_key: str) -> List[Dict[str, Any]]:
    """Clock-hour (UTC) averages for the last 24h, oldest first."""
    first_hour = (utc_now_naive() - timedelta(hours=BUFFER_HOURS - 1)).replace(
        minute=0, second=0, microsecond=0)
    sums: Dict[datetime, float] = defaultdict(float)
    counts: Dict[datetime, int] = defaultdict(int)
    for ts, v in buf.items():
        if ts >= first_hour:
            h = ts.replace(minute=0, second=0, microsecond=0)
            sums[h] += v
            counts[h] += 1
    return [{"time": h.strftime("%Y-%m-%dT%H:00:00"), metric_key: round(sums[h] / counts[h], 4)}
            for h in sorted(sums)]

# Daily PM2.5 averages per sensor, keyed by Ohio-local date string. Past
# days never change, so each sensor's history is loaded once in the
# background and today's value is kept current from PM25_BUFFER.
DAILY_PM25: Dict[str, Dict[str, float]] = {}
HISTORY_WARM: set = set()
HISTORY_DAYS = 35


def _parse_ts(ts: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(ts).rstrip("Z")).replace(tzinfo=None)
    except Exception:
        return None


# ----------------------------------------
# Data Fetching and Generation Functions
# ----------------------------------------


def fetch_pm25_data() -> dict:
    # Widened to cover Central Ohio (Franklin, Delaware, Licking, Fairfield,
    # Union, Knox, Madison, Pickaway) so CAM-LC can add monitors in any of
    # those counties via the Google Sheet with no code change.
    url = (
        "https://www.simpleaq.org/api/getdata?field=pm2.5"
        "&min_lat=39.500000&max_lat=40.600000&min_lon=-83.600000&max_lon=-82.000000"
        f"&utc_epoch={int(time.time()) * 1000}"
    )
    try:
        response = httpx.get(url, timeout=10.0)
        response.raise_for_status()
        print("Fetched PM2.5 data")
        # print(url)
        return response.json()
    except Exception as e:
        print("Error fetching PM2.5 data:", str(e))
        return {}




def random_in_range(min_val: float, max_val: float) -> float:
    return random.uniform(min_val, max_val)


async def _fetch_sensor_field_async(
    client: httpx.AsyncClient,
    sensor_id: str,
    field: str,
    range_hours: int,
    timestamp_str: str,
) -> tuple:
    """Fetch a single field for a single sensor. Returns (sensor_id, field, values, times)."""
    url = (
        f"https://www.simpleaq.org/api/getgraphdata"
        f"?id={sensor_id}&field={field}&rangehours={range_hours}&time={timestamp_str}"
    )
    try:
        resp = await client.get(url, timeout=httpx.Timeout(10.0, read=30.0))
        resp.raise_for_status()
        body = resp.json()
        graph_data = body.get("value", []) or []
        graph_times = body.get("time", []) or []
    except Exception as e:
        print(f"Error fetching {field} for sensor {sensor_id}: {e}")
        graph_data, graph_times = [], []
    return (sensor_id, field, graph_data, graph_times)


async def generate_sensors_async(sensor_json: dict) -> Dict[str, Any]:
    """Build current Sensor objects plus hourly series. PM2.5 comes from the
    in-memory 24h buffer (topped up incrementally); other fields need only
    their latest value, so they fetch the last hour."""
    empty = {"sensors": [], "network_hourly": [], "sensor_hourly": {},
             "readings_12h": 0, "not_reporting": []}
    if not sensor_json:
        # Fetch failed or came back empty: don't report every monitor offline.
        return empty

    # Filter the bbox result down to the sensors CAM-LC curates in the sheet.
    # The SimpleAQ dict key is an internal cuid; each entry's 'name' matches
    # the sheet's Nickname column (case-insensitive). With no sheet
    # configured, keep the whole bbox so nothing breaks during setup.
    allowed = get_allowed_sensors()  # keyed by nickname (lowercased)
    not_reporting = []
    if allowed:
        sensor_json = {
            sid: data
            for sid, data in sensor_json.items()
            if str(data.get("name") or "").strip().lower() in allowed
        }
        present = {str(d.get("name") or "").strip().lower() for d in sensor_json.values()}
        not_reporting = [
            {"nickname": meta["nickname"], "region": meta["region"], "sheet_id": meta.get("sheet_id")}
            for key, meta in allowed.items()
            if key not in present
        ]

    latest_fields = [
        "pressure_hPa", "temperature_C",
        *field_variants("relative_humidity_pct"),
        "pm1.0_ug_m3", "voc_index", "nox_index",
    ]
    timestamp_str = simpleaq_now()
    now_utc = utc_now_naive()

    def pm25_range_hours(sid: str) -> int:
        buf = PM25_BUFFER.get(sid)
        if not buf:
            return BUFFER_HOURS
        gap_h = (now_utc - max(buf)).total_seconds() / 3600
        return max(1, min(BUFFER_HOURS, math.ceil(gap_h) + 1))

    tasks = []
    async with httpx.AsyncClient() as client:
        for sensor_id in sensor_json:
            tasks.append(_fetch_sensor_field_async(
                client, sensor_id, "pm2.5_ug_m3", pm25_range_hours(sensor_id), timestamp_str))
            for f in latest_fields:
                tasks.append(_fetch_sensor_field_async(client, sensor_id, f, 1, timestamp_str))
        results = await asyncio.gather(*tasks, return_exceptions=True)

    # results_map[sensor_id][field] = (values, times)
    results_map: Dict[str, Dict[str, tuple]] = defaultdict(dict)
    for result in results:
        if isinstance(result, Exception):
            print(f"Exception in parallel fetch: {result}")
            continue
        sid, field, graph_data, graph_times = result
        results_map[sid][field] = (graph_data, graph_times)

    # Merge new PM2.5 into each sensor's buffer; drop readings older than 24h
    # and buffers for sensors that are no longer listed.
    cutoff = now_utc - timedelta(hours=BUFFER_HOURS)
    for store in [PM25_BUFFER, *FIELD_BUFFERS.values()]:
        for sid in [sid for sid in store if sid not in sensor_json]:
            del store[sid]
    for key in [k for k in BACKFILLED if k[0] not in sensor_json]:
        BACKFILLED.discard(key)
    for sid in sensor_json:
        fetched = results_map.get(sid, {})
        values, times = fetched.get("pm2.5_ug_m3", ([], []))
        _merge_readings(PM25_BUFFER.setdefault(sid, {}), values, times, cutoff)
        for field in EXTRA_BUFFER_FIELDS:
            buf = FIELD_BUFFERS[field].setdefault(sid, {})
            for variant in field_variants(field):
                values, times = fetched.get(variant, ([], []))
                _merge_readings(buf, values, times, cutoff)

    def rolling_hourly(readings) -> List[Optional[float]]:
        """Average into 60-minute windows ending now (index 0 = last 60 min).
        Rolling windows keep the newest hour from being a nearly empty
        partial bucket right after the top of the hour."""
        buckets: List[List[float]] = [[] for _ in range(NOWCAST_HOURS)]
        for ts, v in readings:
            age_h = (now_utc - ts).total_seconds() / 3600
            if 0 <= age_h < NOWCAST_HOURS:
                buckets[int(age_h)].append(v)
        return [sum(b) / len(b) if b else None for b in buckets]

    def trend(readings) -> Optional[str]:
        """Last 10 minutes vs the 10 minutes ending 30 minutes ago. Rising or
        falling only past both a 10% and a 1 ug/m3 change, so normal sensor
        jitter reads as steady."""
        def window(lo_min, hi_min):
            vals = [v for ts, v in readings
                    if lo_min <= (now_utc - ts).total_seconds() / 60 < hi_min]
            return sum(vals) / len(vals) if vals else None
        recent, earlier = window(0, 10), window(30, 40)
        if recent is None or earlier is None:
            return None
        threshold = max(1.0, 0.1 * earlier)
        if recent - earlier > threshold:
            return "rising"
        if earlier - recent > threshold:
            return "falling"
        return "steady"

    # Clock hours (UTC) for the last 24h, and today's start in Ohio time
    # expressed as naive UTC (Ohio's offset is whole hours, so local hours
    # line up with UTC hours).
    first_hour = (now_utc - timedelta(hours=BUFFER_HOURS - 1)).replace(minute=0, second=0, microsecond=0)
    local_midnight = datetime.now(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = local_midnight.astimezone(timezone.utc).replace(tzinfo=None)
    today_iso = local_midnight.date().isoformat()

    sensors: List[Sensor] = []
    sensor_hourly: Dict[str, List[Dict[str, Any]]] = {}
    network_by_hour: Dict[datetime, List[float]] = defaultdict(list)
    readings_12h = 0

    for sensor_id, sensor_data in sensor_json.items():
        try:
            name = sensor_data.get("name")
            latitude = sensor_data.get("latitude")
            longitude = sensor_data.get("longitude")
            value = sensor_data.get("value")
            field_data = results_map.get(sensor_id, {})

            def latest(api_field: str):
                """Most recent numeric reading for a field, checking legacy
                field names too. Missing stays None; it never becomes 0."""
                best_val, best_ts = None, None
                for f in field_variants(api_field):
                    values, times = field_data.get(f, ([], []))
                    for i in range(len(values) - 1, -1, -1):
                        try:
                            v = float(values[i])
                        except (TypeError, ValueError):
                            continue
                        ts = _parse_ts(times[i]) if i < len(times) else None
                        if best_val is None or (ts and best_ts and ts > best_ts):
                            best_val, best_ts = v, ts
                        break
                return best_val, best_ts

            readings = sorted(PM25_BUFFER.get(sensor_id, {}).items())  # oldest first
            readings_12h += sum(1 for ts, _ in readings if (now_utc - ts).total_seconds() < 12 * 3600)

            # PM2.5: NowCast over the last 12 hours (EPA's real-time method),
            # falling back to the latest reading without enough history.
            if readings:
                pm25_ts, pm25_latest = readings[-1]
            else:
                pm25_ts = None
                try:
                    pm25_latest = float(value) if value is not None else None
                except (TypeError, ValueError):
                    pm25_latest = None
            nc = nowcast(rolling_hourly(readings))
            if nc is not None:
                pm25, aqi_method = nc, "nowcast"
            else:
                pm25 = pm25_latest if pm25_latest is not None else 0.0
                aqi_method = "instant"

            # Hourly PM2.5 (clock hours) for charts, the network series, and
            # today's daily average.
            hour_sum: Dict[datetime, float] = defaultdict(float)
            hour_n: Dict[datetime, int] = defaultdict(int)
            for ts, v in readings:
                if ts >= first_hour:
                    h = ts.replace(minute=0, second=0, microsecond=0)
                    hour_sum[h] += v
                    hour_n[h] += 1
            hourly = {h: hour_sum[h] / hour_n[h] for h in hour_sum}
            sensor_hourly[sensor_id] = [
                {"time": h.strftime("%Y-%m-%dT%H:00:00"), "pm2.5": round(avg, 4)}
                for h, avg in sorted(hourly.items())
            ]
            for h, avg in hourly.items():
                network_by_hour[h].append(avg)
            today_hours = [avg for h, avg in hourly.items() if h >= today_start_utc]
            if today_hours:
                DAILY_PM25.setdefault(sensor_id, {})[today_iso] = round(
                    sum(today_hours) / len(today_hours), 4)

            temperature, _ = latest("temperature_C")
            humidity, _ = latest("relative_humidity_pct")
            pressure, _ = latest("pressure_hPa")
            pm1, _ = latest("pm1.0_ug_m3")
            voc_index, _ = latest("voc_index")
            nox_index, _ = latest("nox_index")

            allowed_meta = (
                allowed.get(str(name or "").strip().lower(), {}) if allowed else {}
            )
            sensors.append(Sensor(
                id=sensor_id,
                name=name,
                location=Location(lat=float(latitude), lng=float(longitude)),
                pm25=pm25,
                temperature=temperature,
                humidity=humidity,
                pressure=pressure,
                # When the sensor itself last reported PM2.5 (naive UTC). None
                # rather than "now", so a stale sensor isn't shown as fresh.
                lastUpdated=pm25_ts,
                aqi=calculate_aqi(pm25),
                aqiCategory=get_aqi_category(pm25),
                region=allowed_meta.get("region"),
                nickname=allowed_meta.get("nickname"),
                pm1=pm1,
                vocIndex=voc_index,
                noxIndex=nox_index,
                pm25Latest=pm25_latest,
                aqiMethod=aqi_method,
                trend=trend(readings),
            ))
        except Exception as e:
            print(f"Error processing sensor {sensor_data.get('name')}: {e}")

    # Network PM2.5 by clock hour (oldest first): mean of every sensor that
    # reported in that hour.
    network_hourly = [
        {"time": h.strftime("%Y-%m-%dT%H:00:00"),
         "pm2.5": round(sum(v) / len(v), 4), "sensors": len(v)}
        for h, v in sorted(network_by_hour.items())
    ]

    # Keep the daily store bounded.
    oldest_kept = (local_midnight.date() - timedelta(days=HISTORY_DAYS + 5)).isoformat()
    for store in DAILY_PM25.values():
        for d in [d for d in store if d < oldest_kept]:
            del store[d]

    return {"sensors": sensors, "network_hourly": network_hourly,
            "sensor_hourly": sensor_hourly, "readings_12h": readings_12h,
            "not_reporting": not_reporting}


async def backfill_field_buffers() -> None:
    """Fill each sensor's first 24h for the extra chart fields, once. After
    that the 10-minute refresh keeps them current for free."""
    pending = [(s.id, f) for s in DATA["sensors"] for f in EXTRA_BUFFER_FIELDS
               if (s.id, f) not in BACKFILLED]
    if not pending:
        return
    sem = asyncio.Semaphore(4)
    stamp = simpleaq_now()

    async def one(client, sid: str, field: str):
        async with sem:
            got = await asyncio.gather(*[
                _fetch_sensor_field_async(client, sid, variant, BUFFER_HOURS, stamp)
                for variant in field_variants(field)])
        cutoff = utc_now_naive() - timedelta(hours=BUFFER_HOURS)
        buf = FIELD_BUFFERS[field].setdefault(sid, {})
        for _, _, values, times in got:
            _merge_readings(buf, values, times, cutoff)
        BACKFILLED.add((sid, field))

    t0 = time.time()
    async with httpx.AsyncClient() as client:
        await asyncio.gather(*(one(client, sid, f) for sid, f in pending))
    print(f"[buffers] backfilled {len(pending)} sensor-fields ({time.time() - t0:.0f}s)")


async def warm_caches() -> None:
    """Background work after startup: 24h chart buffers first (fast), then the
    35-day daily history (slow, SimpleAQ serves ~6s per week of data)."""
    try:
        await backfill_field_buffers()
    except Exception as e:
        print(f"[buffers] backfill failed, will retry: {e}")
    await warm_history()


async def warm_history() -> None:
    """Load 35 days of daily PM2.5 for every sensor not loaded yet. Past days
    never change, so this runs once per sensor (new sensors get picked up on
    the next run); refresh_data keeps today current from the 24h buffer."""
    pending = [s.id for s in DATA["sensors"] if s.id not in HISTORY_WARM]
    if not pending:
        return
    # Two at a time: SimpleAQ takes ~6s per week of data, and a gentler
    # load keeps API responses quick while history fills in after a deploy.
    sem = asyncio.Semaphore(2)
    today = datetime.now(LOCAL_TZ).date().isoformat()

    async def one(sid: str):
        async with sem:
            try:
                rows = await generate_historical_data(sid, "pm2.5_ug_m3", "30d", strict=True)
            except Exception as e:
                print(f"[history] {sid} not loaded, will retry: {e}")
                return
            store = DAILY_PM25.setdefault(sid, {})
            for r in rows:
                if r["date"] != today and r.get("pm2.5") is not None:
                    store[r["date"]] = r["pm2.5"]
            HISTORY_WARM.add(sid)

    t0 = time.time()
    await asyncio.gather(*(one(sid) for sid in pending))
    print(f"[history] loaded {len(HISTORY_WARM)} sensors ({time.time() - t0:.0f}s)")


def _history_from_store(sensor_id: str, time_range: Optional[str]) -> List[Dict[str, Any]]:
    days = 7 if time_range == "7d" else HISTORY_DAYS
    store = DAILY_PM25.get(sensor_id, {})
    today = datetime.now(LOCAL_TZ).date()
    rows = []
    for offset in range(days - 1, -1, -1):
        d = (today - timedelta(days=offset)).isoformat()
        rows.append({"timestamp": f"{d}T00:00:00", "date": d, "pm2.5": store.get(d)})
    return rows


async def _fetch_chunk_async(
    client: httpx.AsyncClient,
    sensor_id: str,
    api_field: str,
    end_time_iso: str,
    range_hours: int,
) -> Dict[str, Any]:
    """
    Fetch one chunk of data, retrying on network or HTTP errors
    until either success or 30s total elapsed.
    """
    url = (
        f"https://www.simpleaq.org/api/getgraphdata"
        f"?id={sensor_id}"
        f"&field={api_field}"
        f"&rangehours={range_hours}"
        f"&time={end_time_iso}"
    )
    print("url: ", url)
    print("fetch attempt for:", end_time_iso)
    try:
        resp = await client.get(url, timeout=httpx.Timeout(10.0, read=60.0))
        resp.raise_for_status()
    except Exception as e:
        print("  fetch failed:", repr(e))
        raise
    data = await asyncio.to_thread(resp.json)
    data.pop("sensor", None)
    # ensure shape
    return {
        "time": data.get("time", []),
        "value": data.get("value", []),
    }


def _daily_rows(chunks: List[Dict[str, Any]], now: datetime, days_to_return: int,
                output_key: str) -> List[Dict[str, Optional[float]]]:
    """Raw readings -> Ohio-local hourly averages -> daily averages. CPU-bound;
    callers run it on a worker thread."""
    # Adjacent chunks can overlap at their edges, so each timestamp counts once.
    seen_ts = set()
    hourly_sum = defaultdict(float)
    hourly_count = defaultdict(int)
    for chunk in chunks:
        for ts_str, val_str in zip(chunk["time"], chunk["value"]):
            if ts_str in seen_ts:
                continue
            try:
                dt = datetime.fromisoformat(str(ts_str).rstrip("Z")).replace(tzinfo=timezone.utc)
                val = float(val_str)
            except (TypeError, ValueError):
                continue
            seen_ts.add(ts_str)
            hour = dt.astimezone(LOCAL_TZ).replace(minute=0, second=0, microsecond=0)
            hourly_sum[hour] += val
            hourly_count[hour] += 1

    # A day is the mean of its hourly averages, so a burst of readings in one
    # hour doesn't outweigh the rest of the day.
    daily_sum = defaultdict(float)
    daily_count = defaultdict(int)
    for hour, total in hourly_sum.items():
        daily_sum[hour.date()] += total / hourly_count[hour]
        daily_count[hour.date()] += 1

    today = now.astimezone(LOCAL_TZ).date()
    result: List[Dict[str, Optional[float]]] = []
    for offset in range(days_to_return - 1, -1, -1):
        day = today - timedelta(days=offset)
        day_avg = round(daily_sum[day] / daily_count[day], 4) if daily_count[day] else None
        result.append({
            # Local calendar day with no timezone suffix, so browsers parse it
            # as local midnight and label the correct date.
            "timestamp": f"{day.isoformat()}T00:00:00",
            "date": day.isoformat(),
            output_key: day_avg,
        })

    return result


async def generate_historical_data(
    sensor_id: str,
    api_field: str,
    time_range: str,
    strict: bool = False,
) -> List[Dict[str, Optional[float]]]:
    if time_range == "7d":
        days_to_return = 7
    else:  # "30d" or anything else
        days_to_return = 35


    chunk_days  = 7
    chunk_hours = chunk_days * 24


    # map api_field to output key
    output_key = INVERSE_DATA_VAL_DICT.get(api_field)
    if output_key is None:
        raise ValueError(f"No matching output key for API field: {api_field}")


    # build list of chunk end-times
    now = datetime.now(timezone.utc)
    num_chunks = (days_to_return + chunk_days - 1) // chunk_days
    end_times = [
        (now - timedelta(days=i * chunk_days))
        .strftime("%Y-%m-%dT%H:%M:%S.000Z")
        for i in range(num_chunks)
    ]


    # fetch all chunks in parallel
    async with httpx.AsyncClient() as client:
        tasks = [
            _fetch_chunk_async(client, sensor_id, f, et, chunk_hours)
            for f in field_variants(api_field)
            for et in end_times
        ]
        gathered = await asyncio.gather(*tasks, return_exceptions=True)
    if strict and any(isinstance(c, Exception) for c in gathered):
        raise RuntimeError("one or more history chunks failed")
    chunks: List[Dict[str, Any]] = [c for c in gathered if not isinstance(c, Exception)]


    return await asyncio.to_thread(_daily_rows, chunks, now, days_to_return, output_key)




def generate_24hour_data(time, field, sensor_id) -> List[HourlyDataPoint]:
    records = []
    for variant in field_variants(field):
        raw = transform_data_from_url(sensor_id, variant, time, 24)
        for ts, val in zip(raw.get("time", []), raw.get("value", [])):
            try:
                records.append((
                    datetime.fromisoformat(str(ts).rstrip("Z")).replace(tzinfo=timezone.utc),
                    float(val),
                ))
            except (TypeError, ValueError):
                continue

    # Group data by hour
    hourly_data = {}
    for timestamp, value in records:
        hour_key = timestamp.replace(minute=0, second=0, microsecond=0)
        if hour_key not in hourly_data:
            hourly_data[hour_key] = []
        hourly_data[hour_key].append(value)

    # Calculate hourly averages
    result = []
    metric_key = INVERSE_DATA_VAL_DICT.get(field)
    for hour in sorted(hourly_data.keys()):
        values = hourly_data[hour]
        metric_avg = sum(values) / len(values)

        data_point = {
            "time": hour.strftime("%Y-%m-%dT%H:00:00")
        }

        if metric_key:
            data_point[metric_key] = round(metric_avg, 4)


        result.append(data_point)

    return result




def transform_data_from_url(sensor_id: str, field: str, time: str, range_hours: int) -> dict:
    url = f"https://www.simpleaq.org/api/getgraphdata?id={sensor_id}&field={field}&rangehours={range_hours}&time={time}"
    timeouts = httpx.Timeout(10.0, read=60.0, write=60.0)
    try:
        response = httpx.get(url, timeout=timeouts)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as e:
        print(f"HTTP error for {url}: {e}")
        return {"time": [], "value": []}
    except httpx.RequestError as e:
        print(f"Request error for {url}: {e}")
        return {"time": [], "value": []}
    except Exception as e:
        print(f"An unexpected error occurred fetching {url}: {e}")
        return {"time": [], "value": []}
    data.pop("sensor", None)
    return data




def calculate_statistics(sensors: List[Sensor]) -> Dict:
    # A sensor with no readings in 12 hours would contribute a stale value.
    sensors = [s for s in sensors if s.lastUpdated is not None] or sensors
    if not sensors:
        return {}
    pm25_values = [sensor.pm25 for sensor in sensors]
    average = sum(pm25_values) / len(pm25_values)
    maximum = max(pm25_values)
    minimum = min(pm25_values)
    aqi_distribution = {}
    for sensor in sensors:
        category = sensor.aqiCategory.category if sensor.aqiCategory else "Unknown"
        aqi_distribution[category] = aqi_distribution.get(category, 0) + 1
    return {
        "averagePM25": average,
        "maxPM25": maximum,
        "minPM25": minimum,
        "aqiDistribution": aqi_distribution
    }



async def _notify_newly_unhealthy(sensors: List[Sensor]) -> None:
    """Post sensors that just crossed into an unhealthy category to the
    Pipedream alert workflow. Does nothing until VITE_PIPEDREAM_REALTIME is set."""
    unhealthy = {"Unhealthy for Sensitive Groups", "Unhealthy", "Very Unhealthy", "Hazardous"}
    previously_safe_ids = load_prev_safe_ids()
    triggered = [
        s for s in sensors
        if s.aqiCategory and s.aqiCategory.category in unhealthy and s.id in previously_safe_ids
    ]
    save_prev_safe_ids({
        s.id for s in sensors
        if s.aqiCategory and s.aqiCategory.category not in unhealthy
    })
    webhook = os.getenv("VITE_PIPEDREAM_REALTIME")
    if not triggered or not webhook:
        return
    async with httpx.AsyncClient() as client:
        await client.post(webhook, timeout=15.0, json={"sensors": [
            {"name": s.name, "aqi": s.aqi, "category": s.aqiCategory.category}
            for s in triggered
        ]})
    print(f"Alerted on {len(triggered)} newly unhealthy sensors")


async def refresh_data():
    # fetch_pm25_data makes a blocking HTTP call; run it off the event loop
    # so API requests aren't stalled while a refresh is in progress.
    raw_data = await asyncio.to_thread(fetch_pm25_data)
    result = await generate_sensors_async(raw_data)
    sensors = result["sensors"]

    # Publish fresh data first. Alerts run afterwards and can never block it.
    DATA["sensors"] = sensors
    DATA["hourly"] = result["network_hourly"]
    DATA["sensor_hourly"] = result["sensor_hourly"]
    DATA["statistics"] = calculate_statistics(sensors)
    DATA["readings_12h"] = result["readings_12h"]
    DATA["not_reporting"] = result["not_reporting"]
    print("Data refreshed", datetime.now().isoformat())

    try:
        await _notify_newly_unhealthy(sensors)
    except Exception as e:
        print(f"[alerts] skipped: {e}")



# ----------------------------------------
# FastAPI App Setup
# ----------------------------------------

scheduler = AsyncIOScheduler()
scheduler.add_job(refresh_data, 'interval', minutes=10)
scheduler.add_job(warm_caches, 'interval', minutes=30)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Load current data, start the scheduler, and load daily history in
    the background so startup isn't held up by it."""
    await refresh_data()
    scheduler.start()
    history_task = asyncio.create_task(warm_caches())
    yield
    history_task.cancel()
    scheduler.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # You can restrict this to your frontend URL(s)
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.get("/health")
def health():
    return {"status": "ok", "sensors": len(DATA["sensors"]), "timestamp": datetime.now().isoformat()}


@app.get("/api/sensors", response_model=List[Sensor])
def get_sensors():
    return DATA["sensors"]

@app.get("/api/refreshtable")
async def refresh_table():
    await refresh_data()
    return DATA["sensors"]



@app.get("/api/historical")
async def get_historical(
    sensor_id: Optional[str] = Query(None),
    metric:    Optional[str] = Query(None),
    time_range: Optional[str] = Query(None),
):
    if not sensor_id:
        if not DATA["sensors"]:
            return []
        sensor_id = DATA["sensors"][0].id
    if not metric:
        metric = "pm2.5"
    backend_field = DATA_VAL_DICT.get(metric)
    if backend_field is None:
        return []

    if backend_field == "pm2.5_ug_m3" and sensor_id in HISTORY_WARM:
        return _history_from_store(sensor_id, time_range)

    cache_key = f"historical:{sensor_id}:{backend_field}:{time_range}"
    cached = cache.get(cache_key)
    if cached is not None:
        if not cache.is_fresh(cache_key, max_age=600):
            asyncio.create_task(_refresh_historical_cache(cache_key, sensor_id, backend_field, time_range))
        return cached

    # Requests for the same uncached chart share one SimpleAQ fetch (the
    # dashboard prefetches 7d/30d, so a click often lands mid-fetch).
    task = HIST_INFLIGHT.get(cache_key)
    if task is None:
        task = asyncio.create_task(generate_historical_data(sensor_id, backend_field, time_range))
        HIST_INFLIGHT[cache_key] = task
        task.add_done_callback(lambda _t: HIST_INFLIGHT.pop(cache_key, None))
    result = await asyncio.shield(task)
    cache.set(cache_key, result)
    return result

async def _refresh_historical_cache(cache_key, sensor_id, backend_field, time_range):
    try:
        result = await generate_historical_data(sensor_id, backend_field, time_range)
        cache.set(cache_key, result)
    except Exception as e:
        print(f"Background cache refresh failed: {e}")




@app.get("/api/hourly")
def get_hourly(sensor_id: Optional[str] = Query(None), metric: Optional[str] = Query(None)):
    now = simpleaq_now()

    if not metric:
        metric = "pm2.5"
    if not sensor_id:
        # Network-wide average for PM2.5 (from the latest refresh); other
        # metrics still need a specific sensor.
        if metric == "pm2.5":
            return DATA["hourly"]
        if not DATA["sensors"]:
            return []
        sensor_id = DATA["sensors"][0].id


    backend_field = DATA_VAL_DICT.get(metric)
    if backend_field is None:
        print(f"[WARNING] Unknown metric: {metric}")
        return []

    if backend_field == "pm2.5_ug_m3" and sensor_id in DATA["sensor_hourly"]:
        return DATA["sensor_hourly"][sensor_id]
    if (sensor_id, backend_field) in BACKFILLED:
        return _hourly_from_buffer(FIELD_BUFFERS[backend_field].get(sensor_id, {}), metric)

    cache_key = f"hourly:{sensor_id}:{backend_field}"
    if cache.is_fresh(cache_key, max_age=600):
        return cache.get(cache_key)
    data = generate_24hour_data(now, backend_field, sensor_id)
    cache.set(cache_key, data)
    return data




@app.get("/api/statistics")
def get_statistics():
    return DATA["statistics"]


@app.get("/api/counter")
def get_count():
    """PM2.5 readings received from the network over the last 12 hours."""
    return {
        "count": DATA.get("readings_12h", 0),
        "window_hours": NOWCAST_HOURS,
        "date": datetime.now(LOCAL_TZ).date().isoformat(),
    }



# ----------------------------------------
# New Endpoints: Breathability, Streak, Compare, Export, Network Health
# ----------------------------------------

@app.get("/api/breathability")
def get_breathability():
    if not DATA["sensors"]:
        return {"score": 0, "label": "No data", "description": "No sensors available"}
    sensors = DATA["sensors"]

    def _avg(attr):
        vals = [getattr(s, attr) for s in sensors if getattr(s, attr) is not None]
        return sum(vals) / len(vals) if vals else None

    avg_pm25 = _avg("pm25") or 0.0
    avg_humidity = _avg("humidity")
    avg_temp = _avg("temperature")

    pm25_score = max(0, 100 - (avg_pm25 / 50) * 100)
    temp_score = max(0, 100 - abs(avg_temp - 21) * 5) if avg_temp is not None else None
    humidity_score = max(0, 100 - abs(avg_humidity - 45) * 2) if avg_humidity is not None else None

    # Weight PM2.5 60/20/20 with temp and humidity; if a weather metric has no
    # data anywhere, drop it and renormalize instead of scoring it as 0.
    parts = [(pm25_score, 0.6), (temp_score, 0.2), (humidity_score, 0.2)]
    parts = [(v, w) for v, w in parts if v is not None]
    score = round(sum(v * w for v, w in parts) / sum(w for _, w in parts))
    score = max(0, min(100, score))

    if score >= 80: label, desc = "Excellent", "Perfect conditions for outdoor activities"
    elif score >= 60: label, desc = "Good", "Great day to be outside"
    elif score >= 40: label, desc = "Fair", "Consider limiting prolonged outdoor exertion"
    elif score >= 20: label, desc = "Poor", "Sensitive groups should stay indoors"
    else: label, desc = "Very Poor", "Everyone should limit outdoor exposure"

    return {"score": score, "label": label, "description": desc,
            "components": {
                "pm25": round(pm25_score),
                "temperature": round(temp_score) if temp_score is not None else None,
                "humidity": round(humidity_score) if humidity_score is not None else None,
            }}


@app.get("/api/streak")
def get_streak():
    """Consecutive days (ending today) the network's average daily PM2.5
    stayed in the EPA "Good" range."""
    warm = list(HISTORY_WARM)
    if not warm:
        return {"days": 0, "active": False}
    today = datetime.now(LOCAL_TZ).date()
    streak = 0
    for offset in range(HISTORY_DAYS):
        d = (today - timedelta(days=offset)).isoformat()
        vals = [DAILY_PM25[sid][d] for sid in warm if d in DAILY_PM25.get(sid, {})]
        if not vals:
            if offset == 0:
                continue  # nothing reported yet today
            break
        if sum(vals) / len(vals) <= AQI_BREAKPOINTS[0]["max"]:
            streak += 1
        else:
            break
    return {"days": streak, "active": streak > 0}


@app.get("/api/compare")
async def compare_sensors(
    sensors: str = Query(..., description="Comma-separated sensor IDs"),
    metric: str = Query("pm2.5"),
    time_range: str = Query("24h"),
):
    sensor_ids = [s.strip() for s in sensors.split(",")]
    backend_field = DATA_VAL_DICT.get(metric, "pm2.5_ug_m3")
    results = {}
    if time_range == "24h":
        for sid in sensor_ids:
            if backend_field == "pm2.5_ug_m3" and sid in DATA["sensor_hourly"]:
                data = DATA["sensor_hourly"][sid]
            elif (sid, backend_field) in BACKFILLED:
                data = _hourly_from_buffer(FIELD_BUFFERS[backend_field].get(sid, {}),
                                           INVERSE_DATA_VAL_DICT[backend_field])
            else:
                data = generate_24hour_data(simpleaq_now(), backend_field, sid)
            sensor_name = next((s.name for s in DATA["sensors"] if s.id == sid), sid)
            results[sensor_name] = data
    else:
        tasks = [generate_historical_data(sid, backend_field, time_range) for sid in sensor_ids]
        fetched = await asyncio.gather(*tasks, return_exceptions=True)
        for sid, data in zip(sensor_ids, fetched):
            if isinstance(data, Exception):
                continue
            sensor_name = next((s.name for s in DATA["sensors"] if s.id == sid), sid)
            results[sensor_name] = data
    return results


@app.get("/api/export")
async def export_data(
    format: str = Query("csv"),
    sensor_id: Optional[str] = Query(None),
    time_range: str = Query("7d"),
):
    if not sensor_id and DATA["sensors"]:
        sensor_id = DATA["sensors"][0].id
    if not sensor_id:
        return {"error": "No sensors available"}

    data = await generate_historical_data(sensor_id, "pm2.5_ug_m3", time_range)

    if format == "csv":
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=["date", "pm2.5"], extrasaction="ignore")
        writer.writeheader()
        for row in data:
            writer.writerow(row)
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=clearskies_{time_range}.csv"}
        )
    return data


@app.get("/api/network-health")
def get_network_health():
    """Status of every monitor: online, delayed, offline, or on the CAM-LC
    sheet but missing from SimpleAQ entirely (not_reporting)."""
    now = utc_now_naive()  # lastUpdated is naive UTC from SimpleAQ timestamps
    sensor_health = []
    for s in DATA["sensors"]:
        last = s.lastUpdated
        minutes_ago = round((now - last).total_seconds() / 60) if last else None
        if minutes_ago is not None and minutes_ago < 30:
            status = "online"
        elif minutes_ago is not None and minutes_ago < 120:
            status = "delayed"
        else:
            status = "offline"

        # Twelve straight hours of exactly 0 is a dead particle sensor, not
        # clean air: the weather readings keep coming while PM stays flat.
        pm_stuck = last is not None and s.aqiMethod == "nowcast" and s.pm25 == 0
        issues = []
        if last is None:
            issues.append("No PM2.5 in 12 h")
        elif pm_stuck:
            issues.append("PM2.5 stuck at 0")
        for label, value in (("temperature", s.temperature), ("humidity", s.humidity),
                             ("pressure", s.pressure)):
            if value is None:
                issues.append(f"No {label}")

        # -25 for each core reading that's missing or not trustworthy.
        missing = [last is None or pm_stuck, s.temperature is None,
                   s.humidity is None, s.pressure is None]
        sensor_health.append({
            "id": s.id, "name": s.name, "nickname": s.nickname, "region": s.region,
            "status": status,
            "minutes_since_update": minutes_ago,
            "data_quality": 100 - 25 * sum(missing),
            "issues": issues,
            "location": {"lat": s.location.lat, "lng": s.location.lng},
        })

    not_reporting = DATA.get("not_reporting", [])
    online = sum(1 for x in sensor_health if x["status"] == "online")
    expected = len(sensor_health) + len(not_reporting)
    overall = round(online / expected * 100) if expected else 0
    return {
        "sensors": sensor_health,
        "not_reporting": not_reporting,
        "overall_health": overall,
        "total": expected,
        "online": online,
    }


# ----------------------------------------
# Run the Server (Uvicorn)
# ----------------------------------------
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=3001)
