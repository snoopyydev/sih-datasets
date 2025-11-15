"""
Fetch daily weather (2020-01-01 -> 2024-12-31) for Jharkhand districts using:
- NASA POWER daily point API for weather variables (safe parameters)
- Hargreaves formula to compute daily evapotranspiration

Uses hardcoded district lat/lon (no geocoding) to avoid Nominatim 403.
Outputs:
    weather_output/weather_<District>_2020_2024.json
    weather_output/weather_Jharkhand_2020_2024_combined.json
"""

import os, time, math, json, requests
from datetime import datetime
from tqdm import tqdm


DISTRICT_COORDS = {
    "Ranchi": (23.3701, 85.3250),
    "Hazaribagh": (24.0867, 85.4912),
    "Dhanbad": (23.7953, 86.4310),
    "Deoghar": (24.4898, 86.6990),
    "Godda": (24.8646, 87.2985),
    "Giridih": (24.3315, 86.1548),
    "Palamu": (24.2213, 84.1726),
    "Gumla": (23.1604, 84.4600),
    "East Singhbhum": (22.6132, 86.3819),
    "West Singhbhum": (22.4283, 85.5317)
}

STATE = "Jharkhand"
START = "20200101"   # nasa shit
END   = "20241231"
OUT_DIR = "weather_output"

# polite delays & retry settings for NASA POWER
POWER_DELAY = 1.0
REQUEST_RETRIES = 3
RETRY_DELAY = 3.0

# NASA POWER safe parameter list
NASA_PARAMETERS_LIST = [
    "T2M_MIN", "T2M_MAX", "T2M", "PRECTOT", "RH2M", "WS2M", "ALLSKY_SFC_SW_DWN"
]
NASA_PARAMS = ",".join(NASA_PARAMETERS_LIST)

USER_AGENT = "KrishiMitraBot/1.0 (contact: you@example.com)"  # optional contact replace

os.makedirs(OUT_DIR, exist_ok=True)

# helper funcs
def safe_request_get(url, params=None, headers=None, timeout=60, max_retries=REQUEST_RETRIES):
    headers = headers or {"User-Agent": USER_AGENT}
    attempt = 0
    while attempt < max_retries:
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            attempt += 1
            if attempt >= max_retries:
                raise
            time.sleep(RETRY_DELAY * attempt)

def fetch_nasa_power_point(lat, lon, start=START, end=END):
    base = "https://power.larc.nasa.gov/api/temporal/daily/point"
    params = {
        "start": start,
        "end": end,
        "latitude": lat,
        "longitude": lon,
        "community": "ag",
        "format": "JSON",
        "parameters": NASA_PARAMS,
        "time-standard": "UTC"
    }
    r = safe_request_get(base, params=params, timeout=120)
    return r.json()

def safe_get_param(props, key, date):
    try:
        return props.get(key, {}).get(date)
    except Exception:
        return None

def _format_date_yyyymmdd(s):
    try:
        if "-" in s:
            return s
        dt = datetime.strptime(s, "%Y%m%d")
        return dt.strftime("%Y-%m-%d")
    except:
        return s

def _day_of_year_from_yyyymmdd(s):
    if "-" in s:
        dt = datetime.strptime(s, "%Y-%m-%d")
    else:
        dt = datetime.strptime(s, "%Y%m%d")
    return dt.timetuple().tm_yday


def extraterrestrial_radiation(lat_deg, doy):
    lat = math.radians(lat_deg)
    dr = 1 + 0.033 * math.cos(2 * math.pi * doy / 365.0)
    delta = 0.409 * math.sin(2 * math.pi * doy / 365.0 - 1.39)
    ws = math.acos(-math.tan(lat) * math.tan(delta))
    Gsc = 0.0820
    Ra = (24 * 60 / math.pi) * Gsc * dr * (ws * math.sin(lat) * math.sin(delta) + math.cos(lat) * math.cos(delta) * math.sin(ws))
    return Ra

def hargreaves_eto(tmin, tmax, tmean, lat_deg, doy):
    if any(v is None for v in [tmin, tmax, tmean, lat_deg, doy]):
        raise ValueError("Missing values for Hargreaves")
    Ra = extraterrestrial_radiation(lat_deg, doy)
    eto = 0.0023 * Ra * ((tmax - tmin) ** 0.5) * (tmean + 17.8)
    return eto

def parse_power_to_rows(power_json, lat_for_eto):
    props = power_json.get("properties", {}).get("parameter", {})
    if not props:
        return []
    any_param = next(iter(props))
    dates = sorted(props[any_param].keys())
    rows = []
    for d in dates:
        date_key = d
        def to_float(x):
            try:
                if x is None:
                    return None
                return float(x)
            except:
                return None

        tmin = to_float(safe_get_param(props, "T2M_MIN", date_key))
        tmax = to_float(safe_get_param(props, "T2M_MAX", date_key))
        tavg = to_float(safe_get_param(props, "T2M", date_key))
        rainfall = to_float(safe_get_param(props, "PRECTOT", date_key))
        humidity = to_float(safe_get_param(props, "RH2M", date_key))
        wind = to_float(safe_get_param(props, "WS2M", date_key))
        solar = to_float(safe_get_param(props, "ALLSKY_SFC_SW_DWN", date_key))

        row = {
            "date": _format_date_yyyymmdd(date_key),
            "temp_min": tmin,
            "temp_max": tmax,
            "temp_avg": tavg,
            "rainfall_mm": rainfall,
            "humidity_percent": humidity,
            "solar_radiation": solar,
            "wind_speed": wind,
            "evapotranspiration": None,
            "soil_temp": None,
            "cloud_cover": None
        }

        if (tmin is not None) and (tmax is not None):
            tmean = tavg if (tavg is not None) else (tmin + tmax) / 2.0
            try:
                doy = _day_of_year_from_yyyymmdd(date_key)
                eto = hargreaves_eto(tmin, tmax, tmean, lat_for_eto, doy)
                row["evapotranspiration"] = round(eto, 4)
            except Exception:
                row["evapotranspiration"] = None

        rows.append(row)
    return rows

# main
def main():
    summary = []
    for district, (lat, lon) in DISTRICT_COORDS.items():
        print(f"\nProcessing district: {district} (lat={lat}, lon={lon})")
        time.sleep(0.5)

        # Fetch NASA POWER
        print("  Requesting NASA POWER...")
        try:
            power_json = fetch_nasa_power_point(lat, lon)
        except Exception as e:
            print(f"  NASA POWER request failed for {district}: {e}")
            continue

        # polite delay
        time.sleep(POWER_DELAY)

        # parse rows
        try:
            rows = parse_power_to_rows(power_json, lat_for_eto=lat)
            print(f"  Rows returned: {len(rows)}")
        except Exception as e:
            print(f"  Failed to parse NASA POWER for {district}: {e}")
            continue

        out = {
            "location": {
                "state": STATE,
                "district": district,
                "latitude": lat,
                "longitude": lon
            },
            "weather_time_series": rows
        }

        safe_name = district.replace(" ", "_")
        out_path = os.path.join(OUT_DIR, f"weather_{safe_name}_2020_2024.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, ensure_ascii=False)
        print("  Saved:", out_path)
        summary.append({"district": district, "lat": lat, "lon": lon, "rows": len(rows), "file": out_path})

    combined = {"state": STATE, "districts": []}
    for s in summary:
        try:
            with open(s["file"], "r", encoding="utf-8") as f:
                combined["districts"].append(json.load(f))
        except Exception:
            continue
    combined_path = os.path.join(OUT_DIR, "weather_Jharkhand_2020_2024_combined.json")
    with open(combined_path, "w", encoding="utf-8") as f:
        json.dump(combined, f, indent=2, ensure_ascii=False)
    print("\nSaved combined file:", combined_path)
    print("Done.")

if __name__ == "__main__":
    main()
