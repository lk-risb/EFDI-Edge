#!/usr/bin/env python3
"""sitaware_layer.py — Zenoh EFDI track topics → NVG 2.0.2 feed for SitaWare.

Converts live EFDI tracks to NVG items (APP-6 / 2525 symbol codes, position,
modifiers, extended data) and keeps them as one NVG document. This file is how a
track looks and what the feed holds; whoever serves the feed (c2/sitaware.py in
direct mode) has the connections and their settings. SitaWare pulls it with an
"NVG Import Subscription".
"""

import hashlib
import math
import os
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime, timezone

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from layers.vendors.tak.tak_layer import (
    _TOPIC_COT,
    _build_remarks,
    _shown_source,
    _callsign as _cot_callsign,
    _course,
    _sensor_alert_side,
    _speed_ms,
    _vertices,
    _width,
    _opacity,
    altitude,
    drawable,
    ground_contact,
    _uid as _cot_uid,
)
from protocols.vendors.random import edge_raw
from layers.vendors.tak import radar_marker
from protocols.vendors.random import finite, ground_unit, shapes
from protocols.vendors.random.airframe import is_rotorcraft, military_role

NVG_NS      = "https://tide.act.nato.int/schemas/2012/10/nvg"
NVG_VERSION = "2.0.2"
# ExtendedDataType/SimpleDataSectionType both require this (nvg.types.2.0.xsd)
# — an opaque identifier for EFDI's own ad-hoc field vocabulary, not a
# fetchable resource (the attribute is xs:string, not xs:anyURI).
NVG_SCHEMA_REF = "urn:efdi:nvg-fields"
STALE_S     = 120   # delete tracks older than this, unless _TOPIC_STALE_S says longer
MAX_SHAPE_POINTS = 20000   # a drawn shape is cut to this many vertices; the bridges simplify below it

# APP-6(B) SIDC codes — keyed by new schema wildcard patterns. `civ`/`mil`
# affiliation means "civilian traffic"/"military traffic" with no posture
# judgment implied, so these render as the neutral affiliation letter (N)
# unconditionally; a real hostile/friendly/neutral classification comes from
# the actual data (SAPIENT classification, IFF, an explicit source
# affiliation field) via the dedicated topic entries, not from nationality.
# ** matches zero-or-more Zenoh path segments.
def _wing(sidc: str, military: bool = False):
    """The SIDC of an aircraft, rotary wing (H) instead of fixed wing (F) when its aircraft_type is a helicopter and, for a
    military aircraft, its role (C cargo, F fighter, K tanker ...) when the type has one."""
    def resolve(track: dict) -> str:
        kind, category = track.get("aircraft_type"), track.get("emitter_category_str")
        if category == "UAV":                     # the aircraft's own ADS-B category
            return sidc[:4] + "MFQ---*****"
        wing = "H" if category == "rotorcraft" or is_rotorcraft(kind) else "F"
        return sidc[:5] + wing + (military_role(kind) if military and military_role(kind) else sidc[6]) + sidc[7:]
    return resolve


_GROUND_CONTACT_SIDC = {"vehicle": "SNGPEV----*****", "station": "SNGPESR---*****"}


def _civil_air_sidc(track: dict) -> str:
    contact = ground_contact(track)                 # the same rule as TAK's (tak_layer.cot_type_for)
    return _GROUND_CONTACT_SIDC[contact] if contact else _wing("SNAPCF----*****")(track)


def _military_air_sidc(track: dict) -> str:
    return _wing("SNAPMF----*****", True)(track)


def _sensor_sidc(track: dict) -> str:
    return "S{}GPES----*****".format(_sensor_alert_side(track).upper())     # the alert colour, as TAK


def _civil_sea_sidc(track: dict) -> str:
    return "SNSPXF----*****"


def _unknown_air_sidc(track: dict) -> str:
    object_class = str(
        track.get("sapient_class")
        or track.get("remote_id_ua_type")
        or track.get("utm_vehicle_type")
        or track.get("aartos_category")
        or track.get("target_type")
        or track.get("emitter_category_str")
        or ""
    ).lower()
    if any(token in object_class for token in ("drone", "uas", "uav", "quadcopter")):
        return "SUAPMFQ---*****"
    if track.get("icao24") or track.get("peer_icao24"):
        return _civil_air_sidc(track)           # same aircraft another feed reports as civil; see tak_layer
    # No transponder identity and no class: a plain unknown air track. Not "military fixed wing" -- nothing in the source says that,
    # and an aircraft whose transponder is off is exactly an unidentified one.
    return "SUAP------*****"


def _resolve_sidc(resolver, track: dict) -> str:
    return resolver(drawable(track)) if callable(resolver) else resolver



def _friendly_unit_sidc(track: dict) -> str:
    """NFFI units keep the unspecified frame. A TAK marker is a unit frame with the Team/Crew echelon (A) and the function of its type when
    ground_unit knows one. (A TAK user never reaches this feed: force tracking goes to SitaWare through NFFI/FFI only, _left_out_of_nvg.)"""
    if track.get("_ingress") == "tak_server":
        fallback = "UCI---" if ground_unit.is_tak_client(track) else "U-----"       # a user is infantry (as in the NFFI feed), a marker is a plain unit
        return "SFGP{}*{}***".format(ground_unit.tak_function(track.get("cot_type"), track.get("tak_role")) or fallback,
                                     ground_unit.ECHELON_TEAM)
    return "SFGPU-----*****"


def _ground_unit_sidc(affiliation: str):
    """SIDC resolver for a ground unit. Bare "unit" (SxGPU-----) is an empty frame in SitaWare, while
    TAK's a-x-G-U-C shows a combat symbol; this sends combat (UC) for hostile and unknown units
    (friendly and neutral units come from NFFI, which keeps the unspecified frame) and, when the unit's name says what
    it is, the specific MIL-STD-2525B function: infantry UCI, mechanized infantry UCIZ, armor UCA,
    field artillery UCF, reconnaissance UCR."""
    def resolve(track: dict) -> str:
        size = ground_unit.ECHELON.get(str(track.get("echelon") or ""), "*")
        if track.get("arm") in ground_unit.FUNCTION:        # the bridge knows the arm: no guessing from the name
            return "S{}GP{}*{}***".format(affiliation, ground_unit.FUNCTION[track["arm"]], size)
        name = " ".join(str(track.get(key) or "") for key in ("callsign", "label", "name")).lower()
        if "motor rifle" in name or "mechanized" in name or "mechanised" in name:
            function = "UCIZ--"
        elif "tank" in name or "armor" in name or "armour" in name:
            function = "UCA---"
        elif "artillery" in name or "rocket" in name or "howitzer" in name:
            function = "UCF---"
        elif "recon" in name:
            function = "UCR---"
        elif any(word in name for word in ("infantry", "airborne", "marine", "assault", "rifle")):
            function = "UCI---"
        else:
            function = "UC----"
        return "S{}GP{}*{}***".format(affiliation, function, size)
    return resolve


_TOPIC_SIDC = {
    "air/**/civ/aircraft/**":        _civil_air_sidc,
    "air/**/mil/aircraft/**":        _military_air_sidc,
    "air/**/friendly/aircraft/**":   _wing("SFAPMF----*****", True),
    "air/**/friendly/uav/**":        "SFAPMFQ---*****",
    "air/**/hostile/aircraft/**":    _wing("SHAPMF----*****", True),
    # Mirrors friendly/uav. Without it a hostile UAV reached TAK but was dropped
    # from the NVG feed entirely, so the two C2 systems disagreed on whether the
    # track existed at all.
    "air/**/hostile/uav/**":         "SHAPMFQ---*****",
    "air/**/hostile/missile/**":     "SHAPWM----*****",   # missiles
    "air/**/hostile/bomb/**":        "SHAPWB----*****",   # guided (glide) bombs
    "air/**/trail/**":               "SHAP------*****",   # threat paths: only the line is drawn, see track_to_nvg_item
    "air/**/neutral/aircraft/**":    _wing("SNAPMF----*****", True),
    "air/**/neutral/uav/**":         "SNAPMFQ---*****",
    "air/*/unknown/**":              _unknown_air_sidc,      # the side only, never a type that is unknown (see tak_layer._TOPIC_COT)
    "air/*/*/unknown/**":            _unknown_air_sidc,
    # Equipment/Vehicle/Civilian — NOT "UCV", which is Unit/Combat/Aviation and
    # renders every civilian car as a rotary-wing aviation unit. Matches the
    # a-f-G-E-V-C that tak_layer sends for the same track.
    "land/**/civ/vehicle/**":        "SFGPEVC---*****",  # Friendly Civilian Vehicle
    "land/**/neutral/station/**":    "SNGPES----*****",  # Neutral Ground Sensor (HQ-supported)
    "land/**/neutral/radar/**":      "SNGPESR---*****",  # Neutral Ground Radar: a civil radar site
    "land/**/friendly/radar/**":     "SFGPESR---*****",  # Friendly Ground Radar: our own military radar sites (air-defence radars and drone detectors)
    "land/**/friendly/unit/**":      _friendly_unit_sidc,  # Friendly Ground Unit (NFFI); a TAK user by its role and type
    "land/**/hostile/unit/**":       _ground_unit_sidc("H"),   # combat unit, function from its name
    "land/**/neutral/unit/**":       "SNGPU-----*****",
    "land/**/unknown/unit/**":       _ground_unit_sidc("U"),
    # TAK's own things by what TAK says they are (cot.py _entity_from_cot): a device is drawn like a TAK user, an HQ as the 2525B HQ
    # component (UH), equipment and installations with their own frame
    "land/**/friendly/eud/**":       _friendly_unit_sidc,
    "land/**/hostile/eud/**":        _ground_unit_sidc("H"),
    "land/**/neutral/eud/**":        "SNGPU-----*****",
    "land/**/unknown/eud/**":        _ground_unit_sidc("U"),
    **{"land/**/{}/{}/**".format(side, entity): "S{}GP{}*****".format(side[0].upper(), code)
       for side in ("friendly", "hostile", "neutral", "unknown")
       for entity, code in (("hq", "UH----"), ("vehicle", "EV----"), ("sensor", "ES----"), ("equipment", "E-----"),
                            ("installation", "I-----"))},
    "land/**/neutral/sensor/**":     _sensor_sidc,       # a ground sensor, coloured by its last detection (after the line above)
    # NFFI's friendly/unit entity, routed off "land" by its unitSymbol SIDC's
    # Battle Dimension (see nffi.py's OUTPUT_TOPICS). Air/Sea/Space have no
    # Unit/Equipment/Installation split in the standard the way Ground does
    # (confirmed against a real CoT type catalog — no "A-U"/"S-U"/"P-U" entries
    # exist), so the function ID (positions 5-10) stays unspecified dashes
    # instead of a fabricated "unit" letter, same convention already used for
    # the dimension-only space/satellite entries below.
    "air/**/friendly/unit/**":       lambda t: "SFAPMFQ---*****" if _unknown_air_sidc(t) == "SUAPMFQ---*****" else "SFAP------*****",
    "sea/**/friendly/unit/**":       "SFSP------*****",  # covers subsurface too — see nffi.py's S/U -> "sea" note
    "space/**/friendly/unit/**":     "SFPP------*****",
    "land/**/unknown/vehicle/**":    "SUGPEV----*****",
    "land/**/unknown/person/**":     "SUGPUCI---*****",
    **{"land/**/{}/person/**".format(side): "S{}GPUCI---*****".format(side[0].upper()) for side in ("friendly", "hostile", "neutral")},
    # a record that names no kind (generic JSON: entity `unit`): the side and the dimension, see tak_layer
    **{"{}/**/{}/unit/**".format(domain, side): "S{}{}P------*****".format(side[0].upper(), letter)
       for domain, letter, sides in (("air", "A", ("hostile", "neutral")), ("sea", "S", ("hostile", "neutral", "unknown")),
                                     ("space", "P", ("hostile", "neutral", "unknown")))
       for side in sides},
    "land/**/unknown/sensor/**":     "SUGPES----*****",
    "land/**/unknown/overlay/**":    "SUGP------*****",  # a drawing from the other C2: drawn by its geometry, never as a symbol
    "land/**/neutral/zone/**":       "SNGPES----*****",
    # a strike, side = the striker: Stability Operations (coding scheme O),
    # Violent Activities, Explosion (2525C list; SitaWare drew the former S?GPIE---- as an unknown "?")
    "land/**/hostile/incident/**":   "OHVPE-----*****",
    "land/**/friendly/incident/**":  "OFVPE-----*****",
    "land/**/neutral/incident/**":   "ONVPE-----*****",  # civilian and neutral events
    "land/**/unknown/incident/**":   "OUVPE-----*****",
    "land/**/neutral/alert/**":      "SNGPES----*****",
    "sea/**/civ/vessel/**":          _civil_sea_sidc,
    "sea/**/mil/vessel/**":          "SNSPXF----*****",  # Neutral Sea Surface (military)
    "sea/**/friendly/vessel/**":     "SFSPXF----*****",
    "sea/**/hostile/vessel/**":      "SHSPXF----*****",
    "sea/**/neutral/vessel/**":      "SNSPXF----*****",
    "sea/**/unknown/vessel/**":      "SUSPXF----*****",
    "space/**/civ/satellite/**":     "SFPP------*****",  # Friendly Space (satellite)
    "space/**/friendly/satellite/**":"SFPP------*****",
    "space/**/hostile/satellite/**": "SHPP------*****",
    "space/**/neutral/satellite/**": "SNPP------*****",
    "space/**/unknown/satellite/**": "SUPP------*****",
    # Neutral emplaced sensor: supported by HQ 6.22, appropriate for a fixed
    # measuring device, and distinct from the generic ground sensor. The
    # standards-native METOC scheme renders as Unknown in this HQ release.
    "env/weather/station/**":        "SNGPESE---*****",
}


# ---------------------------------------------------------------------------
# Zenoh config
# ---------------------------------------------------------------------------

def _uid(track: dict) -> str:
    return _cot_uid(track)


def _callsign(track: dict, uid: str) -> str:
    """The label of a marker; a TAK user's carries its team, "Alpha (Cyan)", since SitaWare has no team colours."""
    name = _cot_callsign(track, uid)
    if track.get("_ingress") == "tak_server" and track.get("tak_team"):
        return "{} ({})".format(name, track["tak_team"])
    return name


def _cot_type_for_sidc(sidc: str) -> str:
    if sidc.isdigit():                      # APP-6D: affiliation at index 3, symbol set at 4-5
        return "a-{}-{}".format({"2": "f", "3": "f", "4": "n", "5": "h", "6": "h"}.get(sidc[3:4], "u"),
                                {"01": "A", "05": "P", "30": "S"}.get(sidc[4:6], "G"))
    affiliation = {"F": "f", "H": "h", "N": "n", "U": "u"}.get(sidc[1:2], "u")
    dimension = sidc[2:3] if sidc[2:3] in {"A", "G", "S", "P"} else "G"
    return "a-{}-{}".format(affiliation, dimension)


def _iso_timestamp(value: object) -> str | None:
    try:
        numeric_value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric_value):
        return None
    try:
        return (
            datetime.fromtimestamp(numeric_value, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    except (OverflowError, OSError, ValueError):
        return None


def _timestamp(track: dict) -> str | None:
    return _iso_timestamp(track.get("_ts"))


def _xml_safe_text(value: object, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    text = "".join(
        char
        for char in str(value)
        if char in "\t\n\r"
        or "\x20" <= char <= "\ud7ff"
        or "\ue000" <= char <= "\ufffd"
    )
    return text[:limit] if text else None


def _nvg_text(value: object, limit: int = 256) -> str | None:
    text = _xml_safe_text(value, limit)
    return " ".join(text.split()) if text else None


_QNAME_INVALID_RE = re.compile(r"[^A-Za-z0-9_.\-]+")


def _qname_key(label: str) -> str:
    """Convert a human-readable field label into a schema-valid NCName
    (NVG's SimpleData@key is typed xs:QName, per nvg.types.2.0.xsd — no
    spaces or punctuation like "/" or "()" are allowed). Keeps the wording
    recognizable (underscores in place of spaces) rather than inventing an
    opaque code, since SimpleData has no separate human-readable label
    attribute for a viewer to fall back on."""
    slug = _QNAME_INVALID_RE.sub("_", label).strip("_")
    if not slug:
        slug = "Field"
    if not (slug[0].isalpha() or slug[0] == "_"):
        slug = "_" + slug
    return slug


_finite_number = finite.number


def _metadata_text(value: object, limit: int = 256) -> str | None:
    if isinstance(value, (list, tuple)):
        values = [_nvg_text(item, 64) for item in value]
        return _nvg_text(", ".join(item for item in values if item), limit)
    return _nvg_text(value, limit)


def _altitude_from(track: dict, fields: tuple[tuple[str, float], ...]) -> float | None:
    for key, scale in fields:
        number = _finite_number(track.get(key))
        if number is not None:
            return round(number * scale, 1)
    return None


def _barometric_altitude_m(track: dict) -> float | None:
    return _altitude_from(track, (
        ("baro_alt_m", 1.0),
        ("alt_baro_ft", 0.3048),
        ("mode_c_alt_ft", 0.3048),
        ("alt_ft", 0.3048),
    ))


def _geometric_altitude_m(track: dict) -> float | None:
    return _altitude_from(track, (
        ("geo_alt_m", 1.0),
        ("alt_geom_ft", 0.3048),
    ))


def _altitude_modifier_value(track: dict) -> str | None:
    geometric_m = _geometric_altitude_m(track)
    barometric_m = _barometric_altitude_m(track)
    if geometric_m is not None and barometric_m is not None:
        geometric_ft = geometric_m / 0.3048
        barometric_ft = barometric_m / 0.3048
        return "GEO {} ft | {} m | BARO FL{:03d} | {} ft".format(
            round(geometric_ft),
            round(geometric_m),
            round(barometric_ft / 100),
            round(barometric_ft),
        )
    if barometric_m is not None:
        altitude_ft = barometric_m / 0.3048
        return "FL{:03d} | {} ft | {} m | barometric".format(
            round(altitude_ft / 100), round(altitude_ft), round(barometric_m)
        )
    primary = altitude(track)
    if primary:
        altitude_m, source = primary
        return "{} ft | {} m | {}".format(
            round(altitude_m / 0.3048), round(altitude_m), source
        )
    return None


_CARD_LABELS = {
    "CS (callsign)": "Callsign",
    "REG (registration)": "Registration",
    "ICAO (hex address)": "ICAO address",
    "FLAG (country)": "Country",
    "OPR (operator)": "Operator",
    "MODE 3 (squawk)": "Squawk / Mode 3",
    "TIME": "Observation",
    "LAT (latitude)": "Latitude",
    "LON (longitude)": "Longitude",
    "HDG (heading)": "Heading",
    "ALT (Altitude)": "Altitude",
    "V/S (vertical speed)": "Vertical speed",
    "V/S (geometric vertical speed)": "Geometric vertical speed",
    "SPD (speed)": "Speed",
    "GS (ground speed)": "Ground speed",
    "SRC (data source)": "Data source",
    "RDR (radar ID)": "Radar ID",
    "SITE (SAC/SIC)": "SAC / SIC",
    "RNG (range)": "Range / azimuth",
    "RSSI (signal strength)": "Signal strength",
    "ACC (position accuracy)": "Position accuracy",
    "ADS-B ACC (ADS-B accuracy)": "ADS-B accuracy",
    "EMITTER (aircraft category)": "Emitter category",
    "TAS (true airspeed)": "True airspeed",
    "IAS (indicated airspeed)": "Indicated airspeed",
    "MACH (Mach number)": "Mach",
    "MAG HDG (magnetic heading)": "Magnetic heading",
    "SEL ALT (selected altitude)": "Selected altitude",
    "FINAL ALT (target altitude)": "Target altitude",
    "TURN RATE": "Turn rate",
    "TYPE (aircraft)": "Aircraft type",
    "CALL": "Callsign",
    "STATION": "Station",
    "LAT": "Latitude",
    "LON": "Longitude",
    "TEMP": "Temperature",
    "DRONE MAKER / MODEL": "Drone maker / model",
    "DRONE SERIAL": "Drone serial number",
    "DRONE COUNTRY": "Drone registered in",
    "HEIGHT ABOVE GROUND": "Height above ground",
    "HUMIDITY": "Humidity",
    "WIND": "Wind",
    "PRESSURE": "Pressure",
    "CLOUD": "Cloud cover",
    "PRECIP": "Precipitation",
    "SRC": "Data source",
}


def _format_altitude(altitude_m: float, flight_level: bool = False) -> str:
    altitude_ft = altitude_m / 0.3048
    prefix = "FL{:03d} / ".format(round(altitude_ft / 100)) if flight_level else ""
    return "{}{} ft / {} m".format(prefix, round(altitude_ft), round(altitude_m))


def _format_vertical_rate_fpm(value: object) -> str | None:
    rate_fpm = _finite_number(value)
    if rate_fpm is None:
        return None
    return "{:+.0f} ft/min / {:+.1f} m/s".format(rate_fpm, rate_fpm / 196.85)


def _nvg_extended_data(track: dict, uid: str, sidc: str) -> list[tuple[str | None, str, str]]:
    """Build an operator-facing NVG attribute card, aligned with TAK remarks.

    Returns (section_title_or_None, qname_key, value) rows in emission
    order. section_title groups consecutive rows under one real NVG
    <Section> element (SimpleDataSectionType, nvg.types.2.0.xsd) — not a
    fake dash-divider SimpleData row, which the schema has no room for
    inside ExtendedDataType's actual sequence (SimpleData*, Section*).
    qname_key is schema-valid: SimpleData@key is xs:QName.
    """
    result: list[tuple[str | None, str, str]] = []
    used_keys: dict[str, int] = {}
    seen_rows: set[tuple[str, str]] = set()
    current_section: str | None = None

    def add(key: str, value: object, limit: int = 512) -> None:
        if len(result) >= 96:
            return
        clean_label = _nvg_text(key, 96)
        clean_value = _metadata_text(value, limit)
        if not clean_label or clean_value is None:
            return
        dedup_row = (clean_label, clean_value)
        if dedup_row in seen_rows:
            return
        seen_rows.add(dedup_row)
        qname = _qname_key(clean_label)
        count = used_keys.get(qname, 0) + 1
        used_keys[qname] = count
        if count > 1:
            qname = "{}_{}".format(qname, count)
        result.append((current_section, qname, clean_value))

    def section(title: str) -> None:
        nonlocal current_section
        current_section = title

    # Reuse the domain-aware stat-card formatter used by TAK. This preserves
    # the detailed CAT-34/48/62 radar, IFF, flight-plan, maritime, sensor and
    # weather information instead of maintaining a second divergent field map.
    has_altitude_detail = altitude(track) is not None
    remarks = _build_remarks(track, _cot_type_for_sidc(sidc))
    for line in remarks.splitlines():
        if line.startswith("─── ") and line.endswith(" ───"):
            section(line[4:-4].strip())
            continue
        if ": " in line:
            label, value = line.split(": ", 1)
            card_label = _CARD_LABELS.get(label, label)
            # The TAK formatter exposes one generic altitude. The dedicated NVG
            # block below distinguishes pressure flight level from geometric z,
            # so retaining both rows would be redundant and potentially unclear.
            if card_label == "Altitude" and has_altitude_detail:
                continue
            add(card_label, value)
        elif line.strip():
            add("Status", line.strip("[] "))

    # The TAK card selects one primary altitude. NVG can show all independent
    # readings, so add a compact altitude block without conflating geometric
    # altitude with pressure flight level.
    altitude_rows: list[tuple[str, object]] = []
    geometric_m = _geometric_altitude_m(track)
    barometric_m = _barometric_altitude_m(track)
    primary = altitude(track)
    if primary and primary[1] not in {"barometric", "geometric WGS84"}:
        altitude_rows.append(("Primary", "{} ({})".format(
            _format_altitude(primary[0]), primary[1]
        )))
    if barometric_m is not None:
        altitude_rows.append(("Barometric", _format_altitude(barometric_m, True)))
    if geometric_m is not None:
        altitude_rows.append(("Geometric WGS84", _format_altitude(geometric_m)))
    for key, label, scale in (
        ("alt_3d_ft", "Radar 3D", 0.3048),
        ("mode_c_alt_ft", "Mode C", 0.3048),
        ("measured_alt_ft", "Measured", 0.3048),
        ("meas_alt_ft", "Measured", 0.3048),
        ("calc_alt_ft", "Calculated", 0.3048),
        ("sel_alt_mcp_ft", "Selected MCP/FCU", 0.3048),  # CAT-048 I048/250 BDS 4,0
        ("sel_alt_fms_ft", "Selected FMS", 0.3048),      # CAT-048 I048/250 BDS 4,0
        ("final_alt_ft", "Target / final", 0.3048),
    ):
        value = _finite_number(track.get(key))
        if value is not None:
            altitude_rows.append((label, _format_altitude(value * scale)))
    for key, label in (
        ("baro_vr_fpm", "Barometric vertical rate"),
        ("geo_vr_fpm", "Geometric vertical rate"),
    ):
        value = _format_vertical_rate_fpm(track.get(key))
        if value:
            altitude_rows.append((label, value))
    vertical_rate = _finite_number(track.get("vertical_rate_ms"))
    if vertical_rate is not None:
        altitude_rows.append((
            "Vertical rate",
            "{:+.1f} m/s / {:+.0f} ft/min".format(
                vertical_rate, vertical_rate * 196.85
            ),
        ))
    if altitude_rows:
        section("ALTITUDE DETAIL")
        for label, value in altitude_rows:
            add(label, value)

    # No source ever sets "nav_modes" as one string — CAT-048 I048/250 BDS 4,0
    # (_cat48__decode_bds40) sets vnav_active/alt_hold/approach_mode as three
    # separate booleans instead.
    _nav_mode_names = (
        ("vnav_active", "VNAV"),
        ("alt_hold", "ALT HOLD"),
        ("approach_mode", "APPR"),
    )
    nav_modes = ", ".join(name for key, name in _nav_mode_names if track.get(key))
    guidance_rows = (
        ("Autopilot modes", nav_modes or None),
        ("Selected heading", (
            "{}°".format(track["selected_heading_deg"])
            if track.get("selected_heading_deg") is not None else None
        )),
        ("Altimeter / QNH", (
            "{} hPa".format(track["baro_setting_mb"])
            if track.get("baro_setting_mb") is not None else None
        )),
    )
    if any(value is not None for _, value in guidance_rows):
        section("FLIGHT GUIDANCE")
        for label, value in guidance_rows:
            add(label, value)

    quality_rows = (
        ("Position source", track.get("pos_source")),
        ("NACp / position", track.get("nac_p")),
        ("NACv / velocity", track.get("nac_v")),
        ("NIC / integrity", track.get("nic")),
        ("Containment radius", (
            "{} m".format(track["radius_containment_m"])
            if track.get("radius_containment_m") is not None else None
        )),
        ("Position age", (
            "{} s".format(track["position_age_s"])
            if track.get("position_age_s") is not None else None
        )),
        ("SIL", track.get("sil")),
        ("SIL basis", track.get("sil_type")),
        ("Geometric vertical accuracy", track.get("gva")),
        ("System design assurance", track.get("sda")),
        ("ADS-B version", track.get("adsb_version")),
        ("Messages received", track.get("message_count")),
        ("Last message age", (
            "{} s".format(track["message_age_s"])
            if track.get("message_age_s") is not None else None
        )),
        ("Signal strength", (
            "{} dBFS".format(
                track["rssi_db"]
                if track.get("rssi_db") is not None
                else track["rssi_dbfs"]
            )
            if track.get("rssi_db") is not None
            or track.get("rssi_dbfs") is not None
            else None
        )),
    )
    if any(value is not None for _, value in quality_rows):
        section("ADS-B QUALITY")
        for label, value in quality_rows:
            add(label, value)

    detail_rows = (
        ("Aircraft description", track.get("aircraft_description")),
        ("Comment", track.get("comment")),
        ("Sensor ID", track.get("sensor_id")),
        ("Sensor type", track.get("sensor_type")),
    )
    if any(value is not None for _, value in detail_rows):
        section("ADDITIONAL DETAILS")
        for label, value in detail_rows:
            add(label, value)

    section("SYSTEM")
    add("EFDI track ID", uid)
    add("EFDI provenance", "fabric-export")
    return result


def _nvg_modifiers(track: dict, label: str) -> str:
    identity = []
    for field_label, key in (
        ("SRC", "_src"),
        ("ICAO", "icao24"),
        ("REG", "registration"),
        ("MMSI", "mmsi"),
        ("SQ", "squawk"),
    ):
        value = _nvg_text(track.get(key) or track.get("peer_" + key), 48)      # a peer's ids carry the prefix
        if value and key == "_src":
            value = _shown_source(value)
        if value:
            identity.append("{} {}".format(field_label, value))

    modifiers = [("T", label)]
    entity_type = _nvg_text(
        track.get("aircraft_type")
        or track.get("ship_type")
        or track.get("sensor_type"),
        64,
    )
    if entity_type:
        modifiers.append(("V", entity_type))
    if identity:
        modifiers.append(("H", " | ".join(identity)))

    timestamp = _timestamp(track)
    if timestamp:
        modifiers.append(("W", timestamp))
    altitude_modifier = _altitude_modifier_value(track)
    if altitude_modifier:
        modifiers.append(("X", altitude_modifier))
    lat = _finite_number(track.get("lat_deg"))
    lon = _finite_number(track.get("lon_deg"))
    if lat is not None and lon is not None:
        modifiers.append(("Y", "{:.5f}, {:.5f}".format(lat, lon)))
    if any(
        track.get(key) is not None
        for key in ("speed_ms", "ground_speed_kts", "speed_kts", "sog_ms")
    ):
        speed_ms = _speed_ms(track)
        modifiers.append((
            "Z",
            "{} kt | {} km/h".format(
                round(speed_ms / 0.514444), round(speed_ms * 3.6)
            ),
        ))
    squawk = _nvg_text(track.get("squawk"), 16)
    if squawk:
        modifiers.append(("P", squawk))

    status = []
    if track.get("on_ground"):
        status.append("ON GROUND")
    if track.get("is_military"):
        status.append("MILITARY")
    emergency = _nvg_text(track.get("emergency_str"), 48)
    if emergency:
        status.append("EMERGENCY " + emergency.upper())
    if status:
        modifiers.append(("G", " | ".join(status)))

    def safe(value: str) -> str:
        return value.replace(":", "-").replace(";", ",")

    return ";".join("{}:{}".format(key, safe(value)) for key, value in modifiers)


# NVG shape style (a CSS-like `style` attribute on polygon/polyline/circle). Without it SitaWare
# draws every zone in its default style, which is barely visible, while TAK gets coloured outlines
# and 20% red fills. Mirrors tak_layer's zone / wash / country / trail styles. Set
# NVG_SHAPE_STYLE_ENABLE=0 if an HQ release rejects the attribute.
_NVG_COLORS = {"red": "#FF2020", "orange": "#FF8C00", "yellow": "#FFD000", "blue": "#004990", "white": "#FFFFFF"}
# Fill opacity rises with the level, as in tak_layer: lowest (white) 10%, yellow and orange 15%, red 20%.
_NVG_FILL_OPACITY = {"white": "0.1", "yellow": "0.15", "orange": "0.15", "red": "0.2"}


_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _overlay_css(track: dict) -> str | None:
    """The style of a partner's own drawing: its colours, with the width and opacity limits TAK applies (tak_layer._overlay_style)."""
    stroke, fill = track.get("shape_stroke"), track.get("shape_fill")
    parts = []
    if isinstance(stroke, str) and _HEX_COLOR.match(stroke):
        parts.append("stroke:{}".format(stroke.upper()))
        if track.get("shape_stroke_opacity") is not None:
            parts.append("stroke-opacity:{}".format(round(_opacity(track["shape_stroke_opacity"]), 3)))
        if track.get("shape_stroke_width") is not None:
            parts.append("stroke-width:{}".format(round(_width(track["shape_stroke_width"]), 3)))
    if isinstance(fill, str) and _HEX_COLOR.match(fill):
        parts.append("fill:{}".format(fill.upper()))
        parts.append("fill-opacity:{}".format(round(_opacity(track.get("shape_fill_opacity", 0.2)), 3)))
    else:
        parts.append("fill:none")
    return ";".join(parts) if parts != ["fill:none"] else None


def _nvg_shape_style(track: dict) -> str | None:
    if os.environ.get("NVG_SHAPE_STYLE_ENABLE", "1") in {"0", "false", "no"}:
        return None
    if track.get("shape_style") == "overlay":
        return _overlay_css(track)
    level = str(track.get("shape_color") or "").lower()
    color = _NVG_COLORS.get(level)
    if color is None:
        return None
    opacity = _NVG_FILL_OPACITY.get(level, "0.2")
    kind = track.get("shape_style")
    if kind == "trail":
        return "stroke:{};stroke-opacity:0.8;stroke-width:2;fill:none".format(color)
    if kind == "border":
        return "stroke:{};stroke-opacity:1;stroke-width:{};fill:none".format(color, 3 if level == "red" else 2)
    if kind == "wash":
        return "stroke:{};stroke-opacity:0.33;stroke-width:1;fill:{};fill-opacity:{}".format(
            color, color, opacity)
    if kind == "country":
        return "stroke:{};stroke-opacity:0.7;stroke-width:2;fill:{};fill-opacity:{}".format(
            color, color, opacity)
    return "stroke:{};stroke-opacity:1;stroke-width:3;fill:{};fill-opacity:{}".format(
        color, color, opacity)


def track_to_nvg_item(
    track: dict,
    sidc: str,
    symbol_scheme: str = "app6c",
    valid_until: float | None = None,
) -> tuple[str, str] | None:
    """Return (item_id, NVG XML string) or None if no position."""
    track = drawable(track)
    lat = track.get("lat_deg")
    lon = track.get("lon_deg")
    if lat is None or lon is None:
        return None

    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None

    uid   = _uid(track)
    label = _nvg_text(_callsign(track, uid), 128) or uid[-12:]

    ET.register_namespace("", NVG_NS)
    root = ET.Element("{%s}nvg" % NVG_NS, {"version": NVG_VERSION})
    # NVG's own root-level "classification" attribute (nvg.data.xsd nvgType;
    # verified against the vendored 1.5 schema) — "recommended... at least
    # one of the words unclassified, restricted, confidential or secret".
    # Any source protocol that decodes classification data sets this
    # generic key; this is the one place it reaches the wire for NVG.
    if track.get("classification"):
        root.set("classification", str(track["classification"]))

    point_attrs = {
        "uri":    "urn:efdi:" + urllib.parse.quote(uid, safe="-._~"),
        "symbol": ("app06" if sidc.isdigit() else symbol_scheme) + ":" + sidc,   # a 20-digit SIDC is APP-6D
        "label":  label,
        "modifiers": _nvg_modifiers(track, label),
        "x":      str(round(lon, 6)),
        "y":      str(round(lat, 6)),
    }
    primary_altitude = altitude(track)
    if primary_altitude:
        point_attrs["z"] = str(primary_altitude[0])
    if any(track.get(key) is not None for key in ("speed_ms", "ground_speed_kts", "speed_kts", "sog_ms")):
        # NVG's speed attribute is defined in knots (nvg.data.xsd speedType:
        # "the speed the object is moving with, expressed in knots"),
        # not km/h — verified against the vendored 1.5 schema.
        point_attrs["speed"] = str(round(_speed_ms(track) * 1.943844, 2))
    if any(track.get(key) is not None for key in ("heading_deg", "track_deg", "cog_deg")):
        point_attrs["course"] = str(_course(track))

    # A drawn area or line is just that shape, with no anchor marker: a trail's marker would sit on top of
    # the threat's own, and a zone's would be a sensor-looking icon (SNGPES) in the middle of the region.
    # Plain district zones carry no shape_style at all, so any polygon or line track counts. When there is no shape
    # to draw (none usable, or NVG_GEOMETRY_ENABLE=0) the marker stays, except for a trail or a border: hundreds of
    # border lines would become hundreds of markers.
    point = ET.SubElement(root, "{%s}point" % NVG_NS, point_attrs)
    content = point
    geometry = track.get("geometry") if isinstance(track.get("geometry"), dict) else {}
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    drawn = os.environ.get("NVG_GEOMETRY_ENABLE", "1") not in {"0", "false", "no"}
    shape_style = _nvg_shape_style(track)

    def points_attr(values, closed: bool = False) -> str:
        """NVG 2.0 polygon/polyline reference points: one `points` attribute of space-separated
        "lon,lat" pairs (nvg.types.2.0.xsd ListOfLongLatType), not child elements. A polygon is
        closed implicitly, so a repeated first vertex is dropped."""
        pairs = ["{:.6f},{:.6f}".format(x_lon, y_lat) for x_lon, y_lat in _vertices(values)]
        if closed and len(pairs) > 1 and pairs[0] == pairs[-1]:
            pairs.pop()
        return " ".join(pairs)

    # A friendly or hostile object with an area of no stated colour or style keeps its symbol beside the area (as in tak_layer).
    keeps_symbol = not (track.get("shape_color") or track.get("shape_style")) and _cot_type_for_sidc(sidc)[2] in "fh"

    def shape(tag: str, attrs: dict, suffix: str = ""):
        extra = {"uri": "urn:efdi:" + urllib.parse.quote(uid + suffix, safe="-._~"), "label": label}
        if shape_style:
            extra["style"] = shape_style
        return ET.SubElement(root, "{%s}%s" % (NVG_NS, tag), dict(extra, **attrs))

    areas = []
    if drawn and geometry_type == "Polygon" and isinstance(coordinates, list) and coordinates:
        points = points_attr(coordinates[0], closed=True)
        if len(points.split()) >= 3:
            areas.append(shape("polygon", {"points": points}, "-geometry" if keeps_symbol else ""))
    elif drawn and geometry_type == "LineString":
        points = points_attr(coordinates)
        if len(points.split()) >= 2:
            areas.append(shape("polyline", {"points": points}))
    elif drawn and geometry_type == "MultiLineString" and isinstance(coordinates, list):
        for index, values in enumerate(coordinates[:8]):
            points = points_attr(values)
            if len(points.split()) >= 2:
                areas.append(shape("polyline", {"points": points}, "-{}".format(index)))
    if areas and not (keeps_symbol and geometry_type == "Polygon"):
        root.remove(point)
        content = areas[0]
    elif geometry_type in {"Polygon", "LineString", "MultiLineString"} and track.get("shape_style") in ("trail", "border"):
        return None
    # A circle (a CAP area, or a radius alone such as a jamming area) is drawn beside the marker.
    radius_km = finite.number(geometry.get("radius_km") if geometry_type == "Circle" else track.get("radius_km"))
    if drawn and not areas and radius_km and 0 < radius_km * 1000 <= shapes.MAX_RADIUS_M:
        # nvg.data.2.0.xsd CircleType: centre cx/cy in degrees, radius r in METRES.
        shape("circle", {"cx": "{:.6f}".format(lon), "cy": "{:.6f}".format(lat), "r": str(round(radius_km * 1000, 1))}, "-geometry")
    # ContentType's sequence (nvg.data.2.0.xsd) is fixed order: metadata?,
    # ExtendedData?, textInfo?, TimeStamp?, TimeSpan? — ExtendedData MUST
    # come before textInfo/TimeStamp/TimeSpan, not after.
    extended_fields = _nvg_extended_data(track, uid, sidc)
    if extended_fields:
        extended_data = ET.SubElement(
            content, "{%s}ExtendedData" % NVG_NS, {"schemaRef": NVG_SCHEMA_REF}
        )
        sections: dict[str | None, list[tuple[str, str]]] = {}
        section_order: list[str | None] = []
        for section_title, key, value in extended_fields:
            if section_title not in sections:
                sections[section_title] = []
                section_order.append(section_title)
            sections[section_title].append((key, value))
        # ExtendedDataType's own sequence is also fixed order: SimpleData*
        # THEN Section* — ungrouped (section_title is None) rows must all
        # come before any <Section>, never interleaved with them.
        for section_title in sorted(section_order, key=lambda title: title is not None):
            rows = sections[section_title]
            if section_title is None:
                for key, value in rows:
                    ET.SubElement(
                        extended_data, "{%s}SimpleData" % NVG_NS, {"key": key}
                    ).text = value
            else:
                section_el = ET.SubElement(extended_data, "{%s}Section" % NVG_NS, {
                    "label": section_title, "schemaRef": NVG_SCHEMA_REF,
                })
                for key, value in rows:
                    ET.SubElement(
                        section_el, "{%s}SimpleData" % NVG_NS, {"key": key}
                    ).text = value

    text_info = _xml_safe_text(
        _build_remarks(track, _cot_type_for_sidc(sidc)),
        20_000,
    )
    if text_info:
        ET.SubElement(content, "{%s}textInfo" % NVG_NS).text = text_info
    timestamp = _timestamp(track)
    if timestamp:
        ET.SubElement(content, "{%s}TimeStamp" % NVG_NS).text = timestamp
    expiry = _iso_timestamp(valid_until)
    if expiry:
        time_span = ET.SubElement(content, "{%s}TimeSpan" % NVG_NS)
        ET.SubElement(time_span, "{%s}end" % NVG_NS).text = expiry

    xml_str = '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(root, encoding="unicode")
    return uid, xml_str


MAX_ZENOH_PAYLOAD = 1_000_000
# A radar's site marker outlives a silent radar: the decoder sends one status per rotation and repeats nothing, so the lifetime is ours.
RADAR_STALE_S = radar_marker.SILENT_HOLD_S     # RADAR_SILENT_HOLD_S, 10 min by default: the same hold as the TAK layer
_TOPIC_STALE_S = {
    # longer than STALE_S exactly where TAK's table says so, so a marker lives as long in both
    **{pattern: float(stale) for pattern, (_, stale) in _TOPIC_COT.items() if stale > STALE_S and pattern in _TOPIC_SIDC},
    "land/**/neutral/radar/**": RADAR_STALE_S,
    "land/**/friendly/radar/**": RADAR_STALE_S,
    "land/**/unknown/overlay/**": 120.0,     # a TAK drawing is re-sent every 30 s (TAK_INGEST_REPUBLISH_S) and asks for a day
}
_HQ_SYMBOL_SCHEME = "2525b"
_ACCESS_LOG_INTERVAL_S = 60.0


def _env_true(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}



_radar_markers = radar_marker.RadarMarkers()   # beam timing of the radars on the fabric (north marker, rotation period)
_BEAM_STYLE = "stroke:#004990;stroke-opacity:1;stroke-width:2;fill:none"


def _beam_elements(shown_uids: set, now: float | None = None) -> list:
    """The beam of every radar whose marker is in the feed, as an NVG line from the site to its range, at the angle the beam has NOW.
    SitaWare pulls this feed, so it sees the beam where it was at each fetch: how smoothly it moves is its own import interval."""
    out = []
    for status, azimuth, _rotation in _radar_markers.beams(now):
        uid = _uid(status)
        try:
            lat, lon = math.radians(float(status["lat_deg"])), math.radians(float(status["lon_deg"]))
            reach = min(float(status["radar_range_m"]), 1_000_000.0) / 6_371_000.0
        except (KeyError, TypeError, ValueError):
            continue
        if uid not in shown_uids or reach <= 0:
            continue                                     # no marker in the feed (expired, withheld, not released): no beam either
        bearing = math.radians(azimuth)
        end_lat = math.asin(math.sin(lat) * math.cos(reach) + math.cos(lat) * math.sin(reach) * math.cos(bearing))
        end_lon = lon + math.atan2(math.sin(bearing) * math.sin(reach) * math.cos(lat), math.cos(reach) - math.sin(lat) * math.sin(end_lat))
        attrs = {
            "uri": "urn:efdi:" + urllib.parse.quote(uid + "-beam", safe="-._~"),
            "label": "{} BEAM {:.0f}".format(status.get("sensor_name") or "RADAR", azimuth),
            "points": "{:.6f},{:.6f} {:.6f},{:.6f}".format(math.degrees(lon), math.degrees(lat), shapes.wrap_lon(math.degrees(end_lon)),
                                                           math.degrees(end_lat)),
        }
        if os.environ.get("NVG_SHAPE_STYLE_ENABLE", "1") not in {"0", "false", "no"}:
            attrs["style"] = _BEAM_STYLE
        out.append(ET.Element("{%s}polyline" % NVG_NS, attrs))
    return out


# Classification markings by rank, lowest first. NVG has one `classification`, on the document.
_MARKINGS = tuple(re.compile(r"\b{}\b".format(word), re.I) for word in ("UNCLASSIFIED", "RESTRICTED", "CONFIDENTIAL", "SECRET", "TOP[ _-]?SECRET"))


def _document_marking(markings) -> str:
    """The highest of the items' markings; a marking of no known rank is added after it, never dropped."""
    best, unknown = (-1, ""), []
    for marking in sorted(set(markings)):
        rank = max((i for i, word in enumerate(_MARKINGS) if word.search(marking)), default=-1)
        if rank < 0:
            unknown.append(marking)
        elif rank > best[0]:
            best = (rank, marking)
    return " ".join(part for part in [best[1], *unknown] if part)


class NVGFeedCache:
    """Thread-safe, size-bounded snapshot of recently received NVG items."""

    observe = staticmethod(lambda name, value: None)   # the bridge points this at its latency reporter

    def __init__(
        self,
        stale_s: float,
        max_tracks: int,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        if not math.isfinite(stale_s) or stale_s <= 0:
            raise ValueError("stale_s must be a positive finite number")
        if max_tracks <= 0:
            raise ValueError("max_tracks must be positive")
        self._stale_s = stale_s
        self._max_tracks = max_tracks
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._items: dict[str, tuple[str, float, float]] = {}
        self._raw: dict[str, tuple[str, bytes, float, float]] = {}      # feed name -> (source, the document exactly as the edge sent it, seen at, stale_s)

    def upsert(self, track: dict, sidc: str, stale_s: float | None = None) -> str | None:
        item_stale_s = self._stale_s if stale_s is None else stale_s
        if not math.isfinite(item_stale_s) or item_stale_s <= 0:
            raise ValueError("item stale_s must be a positive finite number")
        result = track_to_nvg_item(
            track,
            sidc,
            symbol_scheme=_HQ_SYMBOL_SCHEME,
            valid_until=self._wall_clock() + item_stale_s,
        )
        if result is None:
            return None
        uid, xml = result
        now = self._clock()
        with self._lock:
            if uid not in self._items and len(self._items) >= self._max_tracks:
                oldest_uid = min(self._items, key=lambda key: self._items[key][1])
                del self._items[oldest_uid]
            self._items[uid] = (xml, now, item_stale_s)
        return uid

    def upsert_raw(self, source: str, items: list[tuple[str, str]], stale_s: float | None = None) -> int:
        """Items of a raw NVG document from an edge router (already checked by edge_raw.parse_nvg), keyed by source and item uri."""
        item_stale_s = self._stale_s if stale_s is None else stale_s
        now = self._clock()
        with self._lock:
            for key, xml in items:
                uid = "edge:{}:{}".format(source, key)
                if uid not in self._items and len(self._items) >= self._max_tracks:
                    oldest_uid = min(self._items, key=lambda k: self._items[k][1])
                    del self._items[oldest_uid]
                self._items[uid] = (xml, now, item_stale_s)
        return len(items)

    def set_raw(self, source: str, document: bytes, stale_s: float | None = None) -> str:
        """Keep the latest NVG document of an edge router exactly as received (already checked by edge_raw.check_nvg); it is served unchanged on its own path
        (`<feed>/edge/<name>`), next to the merged feed, so a subscriber that must not lose anything can take the sender's own document. Returns its feed name."""
        name = edge_raw.feed_name(source)
        with self._lock:
            owner = self._raw.get(name)
            if owner is not None and owner[0] != source:                 # two edges with the same last name: the second gets a suffix, nobody is overwritten
                name = "{}-{}".format(name[:57], hashlib.sha1(source.encode()).hexdigest()[:6])
            self._raw[name] = (source, bytes(document), self._clock(), self._stale_s if stale_s is None else stale_s)
        return name

    def raw_document(self, name: str) -> bytes | None:
        now = self._clock()
        with self._lock:
            for key in [k for k, (_, _, seen, stale) in self._raw.items() if now - seen > stale]:
                del self._raw[key]
            entry = self._raw.get(name)
        return None if entry is None else entry[1]

    def raw_names(self) -> list[str]:
        self.raw_document("")                                            # drops the expired ones
        with self._lock:
            return sorted(self._raw)

    def remove(self, track: dict) -> str:
        uid = _uid(track)
        with self._lock:
            self._items.pop(uid, None)
        return uid

    def _snapshot(self) -> list[tuple[str, str]]:
        now = self._clock()
        with self._lock:
            expired = [
                uid for uid, (_, seen_at, stale_s) in self._items.items()
                if now - seen_at > stale_s
            ]
            for uid in expired:
                del self._items[uid]
            ages = sorted(now - seen_at for _, seen_at, _ in self._items.values())
            if ages:
                # How old the items are when SitaWare fetches them: the median is the wait a typical marker had in this feed, the maximum the longest.
                self.observe("feed-item-age-median", ages[len(ages) // 2])
                self.observe("feed-item-age-max", ages[-1])
            # SitaWare draws in document order, the last item on top. Items stay in uid order except the country outlines: a partner's
            # (blue) goes after the rest and an aggressor's (red) last, so a shared edge shows the red line.
            def draw_rank(entry):
                uid, xml = entry
                if "DA-BORDER-" not in uid:
                    return 0
                return 2 if "stroke:#FF2020" in xml else 1
            return sorted(sorted((uid, xml) for uid, (xml, _, _) in self._items.items()), key=draw_rank)

    @staticmethod
    def empty_document() -> bytes:
        """A valid NVG document with no objects: what a standing-by instance answers, so a SitaWare that subscribes to the feed of every instance
        shows each object once (from the one that feeds now) and clears it from the others."""
        ET.register_namespace("", NVG_NS)
        return b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(ET.Element("{%s}nvg" % NVG_NS, {"version": NVG_VERSION}), encoding="utf-8")

    def document(self) -> tuple[bytes, int]:
        snapshot = self._snapshot()
        ET.register_namespace("", NVG_NS)
        root = ET.Element("{%s}nvg" % NVG_NS, {"version": NVG_VERSION})
        count = 0
        markings = []
        for _, item_xml in snapshot:
            # This XML was generated locally by track_to_nvg_item; no external
            # or user-supplied XML is parsed here.
            try:
                item_root = SafeET.fromstring(item_xml)
            except (SafeET.ParseError, DefusedXmlException):
                continue
            if item_root.get("classification"):
                markings.append(item_root.get("classification"))
            for child in item_root:
                root.append(child)
                count += 1
        if markings:
            root.set("classification", _document_marking(markings))
        for beam in _beam_elements({uid for uid, _ in snapshot}):
            root.append(beam)
            count += 1
        body = b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(
            root, encoding="utf-8"
        )
        return body, count


# Force tracking reaches SitaWare only through NFFI/FFI (a deployment's own feeds), never through this NVG feed, so a TAK user is never
# drawn twice or on two layers. The NVG route for TAK users was removed, not switched off: on SitaWare 6.22 its APP-6D
# person symbol drew a "?" under the "app06" tag (measured; 6.21 drew "app6d" as "?" too), and there is no setting to bring it back.
def _left_out_of_nvg(track: dict) -> bool:
    """A TAK client (ground_unit.is_tak_client, the same test as the NFFI and FFI layers): force tracking, never in the NVG feed."""
    return track.get("_ingress") == "tak_server" and ground_unit.is_tak_client(track)


