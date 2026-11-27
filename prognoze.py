"""Meteo.lt prognozės generatorius.

Naudojimas:
  * kaip modulis (FastAPI): generate_message(...)
  * iš komandinės eilutės:   python prognoze.py
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from astral import Observer
from astral.sun import elevation, noon

API_BASE = "https://api.meteo.lt/v1"
FORECAST_TYPE = "long-term"
CACHE_TTL_SECONDS = 600  # nespausti Meteo.lt API per dažnai

API_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
LOCAL_TIMEZONE = ZoneInfo("Europe/Vilnius")
MONTHS = (
    "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
    "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
)

STABILITY_CODES = {"U": "2", "N": "4", "S": "6"}
RAIN_CODES = {"light-rain", "rain", "heavy-rain"}

CONDITION_CODES = {
    "clear": "0",
    "snow": "2",
    "sleet": "3",
    "rain": "6",
    "light-rain": "7",
    "hail": "8",
    "thunderstorms": "9",
    "thunder": "9",
}

_cache = {}
_cache_lock = threading.Lock()


# --------------------------------------------------------------------------
# Meteo.lt API
# --------------------------------------------------------------------------
def get_forecast_data(place_code):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(place_code)
        if hit and now - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]

    url = f"{API_BASE}/places/{place_code}/forecasts/{FORECAST_TYPE}"
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    data = response.json()

    with _cache_lock:
        _cache[place_code] = (now, data)
    return data


# --------------------------------------------------------------------------
# Laiko pagalbinės funkcijos
# --------------------------------------------------------------------------
def parse_utc(value):
    return datetime.strptime(value, API_TIME_FORMAT).replace(tzinfo=timezone.utc)


def format_zulu(value):
    return f"{value:%d%H%M}Z{MONTHS[value.month - 1]}{value:%y}"


# --------------------------------------------------------------------------
# Stabilumo klasė (originali logika, nepakeista)
# --------------------------------------------------------------------------
def initial_stability_class(observer, forecast_utc, cloud_cover):
    if cloud_cover == 100:
        return "N"

    # Lygiai 50 % priskiriame debesuotesnei kategorijai.
    more_clouds = cloud_cover >= 50
    local_time = forecast_utc.astimezone(LOCAL_TIMEZONE)
    solar_noon = noon(observer, date=local_time.date(), tzinfo=LOCAL_TIMEZONE)
    sun_angle = elevation(observer, forecast_utc, with_refraction=False)

    if local_time < solar_noon:
        if sun_angle <= 4:
            return "S"
        if sun_angle <= 32:
            return "N"
        if sun_angle <= 40 and more_clouds:
            return "N"
        return "U"

    if sun_angle > 46:
        return "U"
    if sun_angle > 35:
        return "N" if more_clouds else "U"
    if sun_angle > 12:
        return "N"
    if sun_angle > 5:
        return "N" if more_clouds else "S"
    return "S"


def has_rain_in_three_hourly_records(forecasts, forecast_utc):
    # Papildoma laiko žyma patvirtina, kad seniausio tikrinamo
    # kritulių įrašo intervalas taip pat yra vienos valandos.
    if forecast_utc - timedelta(hours=3) not in forecasts:
        return False

    for offset in range(3):
        record_time = forecast_utc - timedelta(hours=offset)
        record = forecasts.get(record_time)
        if record is None or record.get("conditionCode") not in RAIN_CODES:
            return False

        precipitation = record.get("totalPrecipitation")
        if precipitation is None or precipitation <= 0:
            return False

    return True


def corrected_stability_class(
    initial_class, timestamp, forecast_utc, forecasts, use_rain_correction
):
    # 18 km/h = 5 m/s. Tikriname neapvalintą vėjo greitį.
    if timestamp["windSpeed"] > 5:
        return "N"

    if use_rain_correction and has_rain_in_three_hourly_records(
        forecasts, forecast_utc
    ):
        return "N"

    return initial_class


def cloud_cover_code(cloud_cover):
    if cloud_cover == 0:
        return "3"
    if cloud_cover < 50:
        return "0"
    if cloud_cover < 100:
        return "1"
    return "2"


# --------------------------------------------------------------------------
# Eilutės ir pranešimo formavimas
# --------------------------------------------------------------------------
def format_forecast_line(
    timestamp, forecast_utc, observer, prefix, forecasts, use_rain_correction
):
    downwind_direction = (int(timestamp["windDirection"]) + 180) % 360
    wind_speed_kph = int(timestamp["windSpeed"] * 3.6)
    air_temperature = str(int(timestamp["airTemperature"])).zfill(2)

    humidity = timestamp["relativeHumidity"]
    humidity_code = "-" if humidity is None else str(int(humidity) // 10)
    condition_code = CONDITION_CODES.get(timestamp["conditionCode"], "-")
    cloud_cover = timestamp["cloudCover"]

    initial_class = initial_stability_class(observer, forecast_utc, cloud_cover)
    final_class = corrected_stability_class(
        initial_class, timestamp, forecast_utc, forecasts, use_rain_correction
    )
    stability_code = STABILITY_CODES[final_class]

    return (
        f"{prefix}/{downwind_direction:03d}/{wind_speed_kph:03d}/"
        f"{stability_code}/{air_temperature}/{humidity_code}/"
        f"{condition_code}/{cloud_cover_code(cloud_cover)}//"
    )


def build_place_message(place_code, data, start_utc, blocks, use_rain_correction):
    """Grąžina (eilutės, įspėjimai) vienai vietovei."""
    place = data["place"]
    coordinates = place["coordinates"]
    observer = Observer(
        latitude=coordinates["latitude"],
        longitude=coordinates["longitude"],
    )
    creation_utc = parse_utc(data["forecastCreationTimeUtc"])
    forecasts = {
        parse_utc(record["forecastTimeUtc"]): record
        for record in data["forecastTimestamps"]
    }

    lines = []
    missing = 0
    broken = 0
    total = blocks * 3

    for block in range(blocks):
        block_start = start_utc + timedelta(hours=6 * block)
        block_end = block_start + timedelta(hours=6)

        lines.append(f"AREAM/{place['code']}//")
        lines.append(
            f"ZULUM/{format_zulu(creation_utc)}/"
            f"{format_zulu(block_start)}/{format_zulu(block_end)}//"
        )
        lines.append("UNITM/-/DGT/KPH/C//")

        for offset, prefix in ((0, "WHISKEYM"), (2, "XRAYM"), (4, "YANKEEM")):
            forecast_utc = block_start + timedelta(hours=offset)
            timestamp = forecasts.get(forecast_utc)
            if timestamp is None:
                missing += 1
                continue
            try:
                lines.append(
                    format_forecast_line(
                        timestamp, forecast_utc, observer, prefix,
                        forecasts, use_rain_correction,
                    )
                )
            except (KeyError, TypeError, ValueError):
                broken += 1
        lines.append("")

    warnings = []
    if missing:
        warnings.append(
            f"{place_code}: trūksta {missing} iš {total} eilučių "
            f"(Meteo.lt neturi įrašo tuo laiku)"
        )
    if broken:
        warnings.append(
            f"{place_code}: {broken} eilučių praleista dėl neišsamių duomenų"
        )
    return lines, warnings


def generate_message(
    place_codes, start_utc, duration_hours=24, use_rain_correction=True
):
    """Grąžina (tekstas, įspėjimų sąrašas).

    start_utc – pilna valanda UTC (datetime su tzinfo=UTC).
    duration_hours – 6 kartotinis.
    """
    if start_utc.minute or start_utc.second or start_utc.microsecond:
        raise ValueError("Pradžios laikas turi būti pilna valanda UTC.")
    if duration_hours <= 0 or duration_hours % 6:
        raise ValueError("Trukmė turi būti 6 valandų kartotinis.")
    if not place_codes:
        raise ValueError("Nepasirinkta nė viena vietovė.")

    blocks = duration_hours // 6

    def load(code):
        try:
            return code, get_forecast_data(code), None
        except requests.RequestException as error:
            return code, None, error

    with ThreadPoolExecutor(max_workers=min(4, len(place_codes))) as pool:
        results = list(pool.map(load, place_codes))

    output = []
    warnings = []

    for code, data, error in results:
        if error is not None:
            status = getattr(error.response, "status_code", None)
            if status == 404:
                warnings.append(f"{code}: tokios vietovės Meteo.lt neturi.")
            else:
                warnings.append(f"{code}: nepavyko gauti prognozės ({error}).")
            continue

        try:
            lines, place_warnings = build_place_message(
                code, data, start_utc, blocks, use_rain_correction
            )
        except (KeyError, TypeError, ValueError) as error:
            warnings.append(f"{code}: netikėtas Meteo.lt atsakymo formatas ({error!r}).")
            continue

        output.extend(lines)
        warnings.extend(place_warnings)

    return "\n".join(output).rstrip() + ("\n" if output else ""), warnings


# --------------------------------------------------------------------------
# Paleidimas iš komandinės eilutės
# --------------------------------------------------------------------------
PLACE_CODES = ["plunge", "siauliai", "panevezys"]
START_UTC = None  # pvz., "2026-11-25 12:00:00"; None = artimiausia pilna valanda
DURATION_HOURS = 24
USE_RAIN_CORRECTION = True


def main():
    if START_UTC is None:
        now = datetime.now(timezone.utc)
        start = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    else:
        start = parse_utc(START_UTC)

    text, warnings = generate_message(
        PLACE_CODES, start, DURATION_HOURS, USE_RAIN_CORRECTION
    )
    print(text)
    for warning in warnings:
        print(warning)


if __name__ == "__main__":
    main()
