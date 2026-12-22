#!/usr/bin/env python3
"""tak_layer.py — how a track looks in TAK: topic track records to Cursor-on-Target (CoT) XML. Look only: whoever uses it (c2/tak.py in
direct mode) has the connection to TAK Server.

Send over mutual TLS to TAK Server's streaming port (8089). Do NOT use port 8087: that is the anonymous `stdtcp` input, TAK Server accepts
every byte written to it but does not distribute those events to the 8089 subscribers, so nothing reaches WinTAK/ATAK.

Which keys are drawn, and as what, is _TOPIC_COT below: <domain>/<source>/.../<affiliation>/<entity>/... under the topic root, for the
air, land, sea, space and env domains. sitaware_layer.py has the same keys for SitaWare.
"""

import base64
import math
import os
import re
import struct
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo


from namespace_prefix import topic_root
from protocols.vendors.random import finite, ground_unit, identity, shapes
from protocols.vendors.random.airframe import is_rotorcraft


try:
    import mgrs as _mgrs_lib
    _MGRS    = _mgrs_lib.MGRS()
    _MGRS_RE = re.compile(r'^(\d{1,2}[A-Z])([A-Z]{2})(.*)$')
except Exception:
    _MGRS = None
    _MGRS_RE = None

TOPIC_ROOT = topic_root()

# How long a marker lives without a new report, the same in TAK and SitaWare (sitaware_layer takes its longer ones from _TOPIC_COT).
# The one exception is a radar site: TAK repeats it (keepalive), SitaWare gives it radar_marker.SILENT_HOLD_S.
AIR_STALE_S    = 120
SEA_STALE_S    = 300     # vessels: Class B sends every 30-180s; 5 min covers worst case
LAND_STALE_S   = 120     # ground vehicles
COT_STALE_S    = AIR_STALE_S  # default (air)
SAT_STALE_S    = 300     # satellites: polled every 60s, 5 min gives 5× margin
ENV_STALE_S    = 7200    # weather stations: polled every 15–30 min

# A drawn shape (zone, trail) is cut to this many vertices; the bridges simplify below it.
MAX_SHAPE_POINTS = 20000
# TAK Server refuses to write a CoT event of 65536 bytes or more to its clients ("Attempt to write
# message greater than max size : 65740" in the messaging log), so a bigger zone never reaches a
# client. A polygon that does not fit is simplified to the most vertices that do.
MAX_COT_BYTES = 65000

# Dead-reckoning — extrapolate position forward when sensor updates stop
_DR_TICK_S   = 2.0   # extrapolation interval (seconds)
_DR_MIN_MS   = 5.15  # don't extrapolate below ~10 kt (5.15 m/s)

# Emergency squawk codes (ICAO Annex 10) — labels the track's own CoT remarks
# text (_build_remarks below). Broadcasting a GeoChat alert to every TAK
# client on these conditions is a separate concern; a separate concern from drawing.
_EMERGENCY_SQUAWK = {"7500": "HIJACK", "7600": "COMMS FAILURE", "7700": "MAYDAY"}

# CAT-48 I048/020 target report descriptor TYP subfield (cat.py's _TYP048) —
# which sensor(s) actually produced this specific detection, not the track's
# overall sensor mix (that's track_sensor below).
_DETECTION_TYPE_LABEL = {
    "no_detection": "NO DETECTION (coasted)",
    "psr": "PSR ONLY",
    "ssr": "SSR ONLY",
    "ssr_psr": "SSR + PSR",
    "mode_s_all_call": "MODE-S ALL-CALL",
    "mode_s_roll_call": "MODE-S ROLL-CALL",
    "mode_s_all_call_psr": "MODE-S ALL-CALL + PSR",
    "mode_s_roll_call_psr": "MODE-S ROLL-CALL + PSR",
}

# NATO Mode 1 mission-type codes (5-bit, displayed as 2-digit octal 00–37)
_MODE1_LABEL = {
    "00": "default",         "01": "air defense",     "02": "interceptor",
    "03": "ground attack",   "04": "close air support","05": "interdiction",
    "06": "deep strike",     "07": "anti-sub",
    "10": "fighter",         "11": "attack",          "12": "transport",
    "13": "reconnaissance",  "14": "electronic warfare","15": "tanker",
    "16": "helicopter",      "17": "search & rescue",
    "20": "maritime patrol", "21": "training",        "22": "VIP/government",
    "23": "cargo",           "24": "utility",         "25": "liaison",
    "26": "admin",           "27": "reserved",
    "30": "UAV",             "31": "AWACS/AEW",       "32": "refuelling",
    "33": "medevac",         "34": "special ops",     "35": "mine countermeasures",
    "36": "test/evaluation", "37": "reserved",
}
# AIS nav status values that indicate vessel distress — labels the track's own
# CoT remarks text (_build_remarks below); see the module docstring note above
# _EMERGENCY_SQUAWK for where the actual GeoChat broadcast now lives.
_DISTRESS_NAV = frozenset({"aground", "not_under_command", "not under command"})
_radar_status_lock = threading.Lock()
_radar_status: dict[str, dict] = {}   # "sac-sic" → latest CAT-34 status dict

# `civ`/`mil` affiliation means "civilian traffic"/"military traffic" with no
# posture judgment implied — real friend/hostile/neutral classification comes
# from the actual data (SAPIENT classification, IFF, an explicit source
# affiliation field) and is rendered through the dedicated hostile/friendly/
# neutral topic entries below. Nationality is never a hostility signal on its
# own, so these render as CoT's neutral affiliation unconditionally.
_CIV_AIR_TYPE = "a-n-A-C-F"
_MIL_AIR_TYPE = "a-n-A-M-F"

_PEER_SRC = re.compile(r"^peer-[a-z0-9_-]+?(?=[-:][A-Z]|:|$)")


def _shown_source(src):
    """The peer part of a source tag in capitals next to the protocol (peer-pl-ASTERIX -> PEER-PL-ASTERIX); display only,
    `_src` itself stays lower case because the release rules match on its `peer-` prefix."""
    src = str(src)
    return _PEER_SRC.sub(lambda m: m.group(0).upper(), src, count=1)


def _wing(cot: str):
    """The CoT type of an aircraft: rotary wing (-H) instead of fixed wing (-F) for a helicopter, and the drone type for one whose own ADS-B
    category says so. No role subtype (-C cargo ...): WinTAK has no icon for those and draws only the role letter in the frame."""
    def resolve(track: dict) -> str:
        category = track.get("emitter_category_str")
        if category == "UAV":
            return cot[:4] + "A-M-F-Q"
        return cot[:-1] + "H" if category == "rotorcraft" or is_rotorcraft(track.get("aircraft_type")) else cot
    return resolve


def _friendly_air_type(track: dict) -> str:
    return "a-f-A-M-F-Q" if _unknown_air_type(track) == "a-u-A-M-F-Q" else "a-f-A"


def _unknown_air_type(track: dict) -> str:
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
        return "a-u-A-M-F-Q"
    if track.get("icao24") or track.get("peer_icao24"):
        # Mode-S traffic with no declared affiliation, from a partner feed: the same aircraft another feed
        # reports as civil. One type for it, or the marker flips between the two feeds.
        return _wing(_CIV_AIR_TYPE)(track)
    # No ICAO address, no class: a plain unknown air track (`a-u-A`, the client draws the generic unknown air frame). Not "civil fixed wing"
    # (-C-F): nothing in the source says so, and an aircraft with its transponder off is exactly an unidentified one.
    return "a-u-A"

_CIV_SEA_TYPE = "a-n-S-X-L"

# Ground sensor site alert colouring: the same icon (G-E-S), only the affiliation letter changes with how long ago the sensor reported a
# detection (the sensor's own marker recolours; there is no position of the thing it heard). Red, then yellow, then back to neutral.
_SENSOR_ALERT_HOT_S  = 60    # red  — detection within the last minute
_SENSOR_ALERT_WARM_S = 300   # yellow — cooling down


def _sensor_alert_side(track: dict) -> str:
    """h, u or n: the affiliation letter of an acoustic sensor now (both C2s)."""
    ts = finite.number(track.get("last_detection_ts"))
    if not ts:
        return "n"
    age = time.time() - ts
    return "h" if age <= _SENSOR_ALERT_HOT_S else "u" if age <= _SENSOR_ALERT_WARM_S else "n"


def _sensor_alert_cot_type(track: dict) -> str:
    return "a-{}-G-E-S".format(_sensor_alert_side(track))


# Schema: {domain}/{source}/{modality}/{affiliation}/{entity}/{type}/{id}/{view}
# Wildcards: ** matches zero-or-more segments, so air/**/civ/aircraft/** catches
# any source+modality combination under civil air, and absorbs the trailing
# {type}/{id}/{view} without naming them.
# NOTE: air/trackfusion/fused/** is caught by the broad air/** wildcards below —
# no separate fused entries needed. They also catch SAPIENT, which
# do not go through the radar fusion path.
def _tak_type(default: str, otherwise=None):
    """The kind a TAK track arrived with (a-x-G-..., checked), on the default's side: suspect, joker and faker are drawn as hostile.
    A track without one is drawn as `otherwise` (a resolver), else as `default`."""
    def resolve(track):
        kind = re.fullmatch(r"a-[a-z]-(G(?:-[A-Za-z0-9]+)*)", str(track.get("cot_type") or ""))
        if kind:
            return default[:4] + kind.group(1)
        return otherwise(track) if otherwise else default
    return resolve


_TOPIC_COT = {
    # AIR — affiliation slot drives CoT type. Covers fused tracks
    # (air/trackfusion/fused/**) + SAPIENT.
    # Raw CAT-48 and CAT-20 tracks match too; the gateway's output gate holds them until fusion has seen them.
    "air/**/civ/aircraft/**":    (_wing(_CIV_AIR_TYPE),  AIR_STALE_S),
    "air/**/mil/aircraft/**":    (_wing(_MIL_AIR_TYPE),  AIR_STALE_S),
    # The side is the second or third segment. `**` would also match a TYPE that is unknown, and draw hostile and friendly aircraft as unknown too.
    "air/*/unknown/**":          (_unknown_air_type, AIR_STALE_S),
    "air/*/*/unknown/**":        (_unknown_air_type, AIR_STALE_S),
    # LAND — full affiliation matrix for SitaWare / NFFI
    "land/**/civ/vehicle/**":    ("a-f-G-E-V-C", LAND_STALE_S),
    "land/**/neutral/station/**":("a-n-G-E-S",   LAND_STALE_S),   # ground sensor equipment, as sitaware_layer's SNGPES
    "land/**/friendly/unit/**":  (_tak_type("a-f-G", lambda track: ground_unit.friendly_unit_cot_type(track.get("unit_type") or track.get("sidc"))), LAND_STALE_S),   # NFFI/FFI and SitaWare NVG: by the symbol
    "land/**/hostile/unit/**":   (_tak_type("a-h-G", lambda track: "a-h-G-U-C" + ground_unit.cot_suffix(track.get("arm"))), LAND_STALE_S),   # the arm of service when known, else the generic Combat unit
    "land/**/neutral/unit/**":   (_tak_type("a-n-G-U-C"), LAND_STALE_S),
    "land/**/unknown/unit/**":   (_tak_type("a-u-G-U-C"), LAND_STALE_S),
    # TAK's own things relayed to another TAK server keep the type TAK gave them (cot.py _entity_from_cot names the topic by it)
    **{"land/**/{}/{}/**".format(side, entity): (_tak_type("a-{}-G-{}".format(side[0], code)), LAND_STALE_S)
       for side in ("friendly", "hostile", "neutral", "unknown")
       for entity, code in (("eud", "U-C"), ("hq", "U-H"), ("vehicle", "E-V"), ("sensor", "E-S"), ("equipment", "E"),
                            ("installation", "I"))},
    # NFFI's friendly/unit entity, routed off "land" by its unitSymbol SIDC's
    # Battle Dimension (see nffi.py's OUTPUT_TOPICS). CoT has no Air/Sea/Space
    # equivalent of Ground's "-U-C" (Unit, Combat) — confirmed against a real
    # CoT type catalog (dB-SPL/cot-types' CoTtypes.xml): no "A-U"/"S-U"/"P-U"
    # entries exist at all, only the bare dimension-only tracks below, which
    # this codebase already uses elsewhere (a-u-A, a-f-P). Using those here
    # rather than inventing a finer-grained code.
    "air/**/friendly/unit/**":   (_friendly_air_type, AIR_STALE_S),
    "sea/**/friendly/unit/**":   ("a-f-S",       SEA_STALE_S),  # covers subsurface too — see nffi.py's S/U -> "sea" note
    "space/**/friendly/unit/**":("a-f-P",        SAT_STALE_S),
    "land/**/unknown/vehicle/**":(_tak_type("a-u-G-E-V"),   LAND_STALE_S),
    "land/**/unknown/person/**": (_tak_type("a-u-G-U-C-I"), LAND_STALE_S),
    "land/**/unknown/sensor/**": (_tak_type("a-u-G-E-S"),   LAND_STALE_S),
    **{"land/**/{}/person/**".format(side): ("a-{}-G-U-C-I".format(side[0]), LAND_STALE_S) for side in ("friendly", "hostile", "neutral")},
    # A record that names no kind (generic JSON: entity `unit`): the side and the dimension, nothing more. Land, friendly air and sea
    # units have entries of their own; unknown air falls under air/*/unknown.
    **{"{}/**/{}/unit/**".format(domain, side): ("a-{}-{}".format(side[0], letter), stale)
       for domain, letter, stale, sides in (("air", "A", AIR_STALE_S, ("hostile", "neutral")),
                                            ("sea", "S", SEA_STALE_S, ("hostile", "neutral", "unknown")),
                                            ("space", "P", SAT_STALE_S, ("hostile", "neutral", "unknown")))
       for side in sides},
    # a drawing from the other C2 (cot.drawing from TAK, nvg.py from SitaWare): drawn as a drawing-tool shape by its geometry;
    # TakEchoGuard keeps a TAK drawing out of the TAK it came from
    "land/**/unknown/overlay/**": ("u-d-f",     LAND_STALE_S),
    "land/**/neutral/zone/**":   ("a-n-G-I-R",    LAND_STALE_S),
    # A place hit: the 2525B incident "Explosion" (SxGPIE----), which ATAK/WinTAK
    # resolve from the type's function letters like the a-n-G-E-S-E sensor above. The side is the striker's:
    # friendly = a Ukrainian strike (a place in Russia or Russian-held Ukraine), hostile = a Russian one.
    # The track asks for its own stale time.
    "land/**/hostile/incident/**":  ("a-h-G-I-E",  LAND_STALE_S),
    "land/**/friendly/incident/**": ("a-f-G-I-E",  LAND_STALE_S),
    "land/**/neutral/incident/**":  ("a-n-G-I-E",  LAND_STALE_S),     # civilian and neutral events
    "land/**/unknown/incident/**":  ("a-u-G-I-E",  LAND_STALE_S),
    "land/**/neutral/alert/**":  ("a-n-G-I-R",    LAND_STALE_S),
    # AIR — full affiliation matrix
    "air/**/friendly/aircraft/**": (_wing("a-f-A-M-F"),   AIR_STALE_S),
    "air/**/friendly/uav/**":      ("a-f-A-M-F-Q", AIR_STALE_S),
    "air/**/neutral/uav/**":       ("a-n-A-M-F-Q", AIR_STALE_S),
    "air/**/hostile/aircraft/**":  (_wing("a-h-A-M-F"),   AIR_STALE_S),
    "air/**/neutral/aircraft/**":  (_wing("a-n-A-M-F"),   AIR_STALE_S),
    "air/**/hostile/uav/**":       ("a-h-A-M-F-Q", AIR_STALE_S),
    "air/**/hostile/missile/**":   ("a-h-A-W-M",   AIR_STALE_S),   # missiles
    "air/**/hostile/bomb/**":      ("a-h-A-W-B",   AIR_STALE_S),   # guided (glide) bombs
    "air/**/trail/**":             ("a-h-A",       AIR_STALE_S),   # threat paths (drawn as a line, not a marker)
    # SEA — full affiliation matrix
    "sea/**/civ/vessel/**":      (_CIV_SEA_TYPE,  SEA_STALE_S),
    "sea/**/mil/vessel/**":      ("a-n-S-W-C",   SEA_STALE_S),
    "sea/**/friendly/vessel/**": ("a-f-S-X-L",   SEA_STALE_S),
    "sea/**/hostile/vessel/**":  ("a-h-S-X-L",   SEA_STALE_S),
    "sea/**/neutral/vessel/**":  ("a-n-S-X-L",   SEA_STALE_S),
    "sea/**/unknown/vessel/**":  ("a-u-S-X-L",   SEA_STALE_S),
    # SPACE
    "space/**/civ/satellite/**": ("a-f-P",        SAT_STALE_S),
    "space/**/friendly/satellite/**": ("a-f-P",   SAT_STALE_S),
    "space/**/hostile/satellite/**":  ("a-h-P",   SAT_STALE_S),
    "space/**/neutral/satellite/**":  ("a-n-P",   SAT_STALE_S),
    "space/**/unknown/satellite/**":  ("a-u-P",   SAT_STALE_S),
    # ENV — weather stations and air quality sensors show as ground icons
    "env/weather/station/**":    ("a-n-G-E-S-E", ENV_STALE_S),    # emplaced ground sensor, as sitaware_layer's SNGPESE
    # ACOUSTIC / RF SENSOR SITES — sensor box; recolors green/yellow/red by
    # last_detection_ts (see _sensor_alert_cot_type), same icon throughout
    "land/**/neutral/sensor/**": (_tak_type("a-n-G-E-S", _sensor_alert_cot_type), LAND_STALE_S * 2),
}

# CAT-34 radar status has a dedicated subscriber below because it also updates
# the radar-enrichment store and distinguishes the site from its sweep beam.
# Keep it out of _TOPIC_COT: subscribing through both paths sends the same UID
# twice with competing affiliations, which makes TAK clients flicker, replace,
# or omit the marker depending on update order.
_RADAR_COT_TYPE = "a-n-G-E-S-R"
# A radar site publishing "passive": true (VERA-NG's passive coherent
# location, AARTOS's RF direction-finding antennas — neither transmits, both
# listen) gets the standard CoT type for that, distinct from an emitting
# radar. See CoTtypes.xml's G-U-U-M-S-E subtree (SIGINT/Electronic Warfare).
_RADAR_COT_TYPE_PASSIVE = "a-n-G-U-U-M-S-E-D"
# A radar site publishes on .../radar/<friendly|neutral>/radar: the radars this pod ingests (air-defence radars and drone detectors) are
# our own military sensors, so friendly (blue), and a civil radar is neutral (green), see ASTERIX_CIVIL_RADARS in cat.py.
# _RADAR_COT_TYPE is also the neutral type of the civil ATC ground stations seen in ADS-B.
_MIL_RADAR_COT_TYPE = "a-f-G-E-S-R"
_MIL_RADAR_COT_TYPE_PASSIVE = "a-f-G-U-U-M-S-E-D"


def _radar_cot_type(track: dict, civil: bool = False) -> str:
    if civil:
        return _RADAR_COT_TYPE_PASSIVE if track.get("passive") else _RADAR_COT_TYPE
    return _MIL_RADAR_COT_TYPE_PASSIVE if track.get("passive") else _MIL_RADAR_COT_TYPE

# ATC / ground-station callsigns that appear in ADS-B feeds.
# Transponders belonging to ATC towers, ground vehicles, ATIS etc. show flight ID "TWR",
# "GND", "ATIS" etc.  We reclassify them as neutral ground radar/radio stations instead
# of aircraft so they don't pollute the air picture.
_ATC_EXACT  = frozenset(["TWR", "GND", "ATIS", "APP", "DEP", "APCH", "CTR", "OPS",
                          "RAMP", "CARGO", "FUEL", "FIRE", "MAINT", "VAGON"])
_ATC_SUFFIX = ("TWR", "GND", "ATIS", "APP", "CTR")
_ADS_B_SURFACE_VEHICLE_CATEGORIES = frozenset({"C1", "C2"})


def _is_adsb_surface_vehicle(track: dict) -> bool:
    category = track.get("emitter_category_str") or track.get("category") or ""
    return str(category).strip().upper() in _ADS_B_SURFACE_VEHICLE_CATEGORIES

def _is_ground_station(track: dict) -> bool:
    cs = str(track.get("callsign") or "").strip().upper()
    if cs in _ATC_EXACT:
        return True
    return any(cs.endswith(s) for s in _ATC_SUFFIX) and len(cs) <= 8


def ground_contact(track: dict) -> str | None:
    """"vehicle" or "station" when a CIVIL ADS-B contact is really on the ground (by its emitter category or a tower's flight ID), else
    None. Ask only about a track that would be drawn as a civil aircraft: a military, sided or TAK track is never redrawn, and a drone
    stays a drone."""
    if (track.get("_ingress") == "tak_server" or track.get("emitter_category_str") == "UAV"
            or str(track.get("affiliation") or "").lower() not in ("", "unknown", "civ", "civil")):
        return None
    if _is_adsb_surface_vehicle(track):
        return "vehicle"
    return "station" if _is_ground_station(track) else None


def cot_type_for(track: dict, kind, stale_s: float) -> tuple[str, float]:
    """(CoT type, lifetime) of a track whose key gives `kind` (a type or a resolver) and `stale_s`, as _TOPIC_COT holds them."""
    track = drawable(track)
    cot_type = kind(track) if callable(kind) else kind
    contact = ground_contact(track) if cot_type.startswith(_CIV_AIR_TYPE[:-1]) else None      # civil aircraft, either wing
    if contact:
        return ("a-n-G-E-V" if contact == "vehicle" else _RADAR_COT_TYPE), LAND_STALE_S
    return cot_type, _track_stale_s(track, stale_s)

# ---------------------------------------------------------------------------
# Embedded icon generator — stdlib only, no Pillow needed.
# Icons are pre-rendered at import time and sent as b64image in CoT <usericon>.
# ATAK CIV 5.x honours b64image without needing any installed iconset.
# ---------------------------------------------------------------------------

def _icon_png_b64(shape: str, rgb: tuple, size: int = 32) -> str:
    W = H = size
    cx = cy = W / 2.0
    F = rgb + (255,)
    T = (0, 0, 0, 0)

    def _px(x, y):
        nx = (x - cx) / W
        ny = (y - cy) / H   # positive = down
        if shape == "aircraft":
            # T-shape: narrow fuselage, straight wings, horizontal tail
            body  = (nx / 0.07) ** 2 + (ny / 0.45) ** 2 <= 1.0
            wings = abs(ny + 0.05) <= 0.13 and abs(nx) <= 0.46
            tail  = abs(ny - 0.30) <= 0.08 and abs(nx) <= 0.22
            return F if (body or wings or tail) else T
        if shape == "fighter":
            # Delta/swept wing — wide at mid-body, tapering to nose and tail
            swept = abs(nx) <= max(0.0, 0.44 - abs(ny + 0.08) * 0.78)
            body  = (nx / 0.05) ** 2 + (ny / 0.46) ** 2 <= 1.0
            return F if (swept or body) else T
        if shape == "ship":
            return F if (nx / 0.28) ** 2 + (ny / 0.46) ** 2 <= 1.0 else T
        if shape == "vehicle":
            return F if abs(nx / 0.30) ** 4 + abs(ny / 0.22) ** 4 <= 1.0 else T
        if shape == "car":
            # Top-down car: rectangular body + four wheel-arch ovals at corners
            body = abs(nx) <= 0.22 and abs(ny) <= 0.40
            w1 = (nx + 0.28)**2 / 0.009 + (ny + 0.26)**2 / 0.014 <= 1.0
            w2 = (nx - 0.28)**2 / 0.009 + (ny + 0.26)**2 / 0.014 <= 1.0
            w3 = (nx + 0.28)**2 / 0.009 + (ny - 0.26)**2 / 0.014 <= 1.0
            w4 = (nx - 0.28)**2 / 0.009 + (ny - 0.26)**2 / 0.014 <= 1.0
            return F if (body or w1 or w2 or w3 or w4) else T
        if shape == "satellite":
            # Satellite: rectangular body + two wide solar-panel wings
            body = abs(nx) <= 0.12 and abs(ny) <= 0.12
            panL = -0.46 <= nx <= -0.14 and abs(ny) <= 0.08
            panR =  0.14 <= nx <=  0.46 and abs(ny) <= 0.08
            return F if (body or panL or panR) else T
        if shape == "tower":
            # Lattice antenna / radio tower: thin mast + 3 reducing crossbars
            mast = abs(nx) <= 0.05
            bar1 = abs(ny + 0.10) <= 0.04 and abs(nx) <= 0.18
            bar2 = abs(ny + 0.28) <= 0.04 and abs(nx) <= 0.32
            bar3 = abs(ny + 0.43) <= 0.04 and abs(nx) <= 0.44
            return F if (mast or bar1 or bar2 or bar3) else T
        if shape == "radar":
            # Parabolic dish (upper semicircle arc) + mast + base
            r2   = nx * nx + (ny + 0.15) ** 2
            dish = 0.09 <= r2 <= 0.30 and ny <= -0.15
            mast = abs(nx) <= 0.04 and ny >= -0.15
            base = abs(ny - 0.42) <= 0.04 and abs(nx) <= 0.20
            return F if (dish or mast or base) else T
        return F if nx * nx + ny * ny <= 0.18 else T  # circle (unknown)

    pixels = [_px(x, y) for y in range(H) for x in range(W)]

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"".join(
        b"\x00" + b"".join(bytes(pixels[y * W + x]) for x in range(W))
        for y in range(H)
    )
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode()


_BLUE   = (0, 116, 217)   # 2525C friendly blue
_GREEN  = (0, 164, 0)     # 2525C neutral green
_YELLOW = (255, 215, 0)   # 2525C unknown yellow
_RED    = (220, 20,  20)  # 2525C hostile red

# b64image fallback — used when ATAK doesn't have the iconset installed.
# ATAK CIV 5.x ignores b64image for recognised 2525C types, so we also set
# iconsetpath (below) which is honoured regardless of the CoT type.
#
# Off by default: WinTAK cannot resolve an icon from b64image alone and both
# mis-draws and crashes on hover (see track_to_cot). Set COT_USERICON=1 for an
# ATAK-only audience that wants the custom art.
_USERICON_ENABLED = os.environ.get("COT_USERICON", "") == "1"

_COT_ICON_B64 = {
    # Civil aircraft — T-shaped commercial silhouette, neutral green
    "a-n-A-C-F":   _icon_png_b64("aircraft", _GREEN),
    "a-h-A-C-F":   _icon_png_b64("aircraft", _RED),
    "a-u-A-C-F":   _icon_png_b64("aircraft", _YELLOW),
    # Military aircraft — swept-wing fighter silhouette
    "a-f-A-M-F":   _icon_png_b64("fighter",  _BLUE),   # allied military (blue)
    "a-n-A-M-F":   _icon_png_b64("fighter",  _GREEN),  # unknown military (neutral)
    "a-h-A-M-F":   _icon_png_b64("fighter",  _RED),
    "a-u-A":       _icon_png_b64("fighter",  _YELLOW),
    # Surface vessels — neutral green for civilian, red for hostile
    "a-n-S-X-L":   _icon_png_b64("ship",     _GREEN),
    "a-h-S-X-L":   _icon_png_b64("ship",     _RED),
    # Space / satellite
    "a-f-P":       _icon_png_b64("satellite", _BLUE),
    # Ground
    "a-f-G-E-V-C": _icon_png_b64("car",      _BLUE),
    "a-u-G":       _icon_png_b64("circle",   _YELLOW),
    "a-n-G-I":     _icon_png_b64("circle",   _GREEN),
    "a-n-G-I-R":   _icon_png_b64("tower",    _GREEN),   # Neutral ground installation radio
    "a-n-G-E-S-R": _icon_png_b64("radar",    _GREEN),   # Neutral ground electronic sensor radar (civ ATC)
    "a-f-G-E-S-R": _icon_png_b64("radar",    _BLUE),    # Friendly ground electronic sensor radar (mil)
    "a-h-G-E-S-R": _icon_png_b64("radar",    _RED),     # Hostile ground electronic sensor radar
    "a-f-G-I-B-A": _icon_png_b64("circle",   _BLUE),
    "a-f-G-I-B-O": _icon_png_b64("circle",   _BLUE),
    "a-f-G-I-B-M": _icon_png_b64("circle",   _BLUE),
    "a-n-G-I-B-A": _icon_png_b64("circle",   _GREEN),
    "a-n-G-I-B-O": _icon_png_b64("circle",   _GREEN),
    "a-h-G-I-B-A": _icon_png_b64("circle",   _RED),
    "a-h-G-I-B-O": _icon_png_b64("circle",   _RED),
    "a-h-G-I-B-M": _icon_png_b64("circle",   _RED),
}

# Primary icon path — references the MIL-STD-2525C iconset pre-installed in
# ATAK CIV 5.x.  ATAK renders iconsetpath even when CoT type is standard 2525C,
# giving the correct inner function symbol (plane, ship silhouette) inside the
# 2525C affiliation frame (arc=air, U=sea, box=ground).
_ISET = "34ae1613-9645-4222-a9d2-e5f243dea2865"
_COT_ICONSET = {
    "a-n-A-C-F":   "{}/Neutral/Air/Fixed Wing.png".format(_ISET),
    "a-h-A-C-F":   "{}/Hostile/Air/Fixed Wing.png".format(_ISET),
    "a-f-A-M-F":   "{}/Friendly/Air/Military Fixed Wing.png".format(_ISET),
    "a-n-A-M-F":   "{}/Neutral/Air/Military Fixed Wing.png".format(_ISET),
    "a-h-A-M-F":   "{}/Hostile/Air/Military Fixed Wing.png".format(_ISET),
    "a-u-A":       "{}/Unknown/Air/Military Fixed Wing.png".format(_ISET),
    "a-u-A-C-F":   "{}/Unknown/Air/Fixed Wing.png".format(_ISET),
    "a-f-G-E-V-C": "{}/Friendly/Land/Vehicle.png".format(_ISET),
    "a-n-S-X-L":   "{}/Neutral/Sea/Vessel.png".format(_ISET),
    "a-h-S-X-L":   "{}/Hostile/Sea/Vessel.png".format(_ISET),
    "a-u-G":       "{}/Unknown/Land/Generic.png".format(_ISET),
    "a-n-G-I":     "{}/Neutral/Land/Structure.png".format(_ISET),
    "a-f-G-I-B-A": "{}/Friendly/Land/Airfield.png".format(_ISET),
    "a-f-G-I-B-O": "{}/Friendly/Land/Port.png".format(_ISET),
    "a-f-G-I-B-M": "{}/Friendly/Land/Military Base.png".format(_ISET),
    "a-n-G-I-B-A": "{}/Neutral/Land/Airfield.png".format(_ISET),
    "a-n-G-I-B-O": "{}/Neutral/Land/Port.png".format(_ISET),
    "a-h-G-I-B-A": "{}/Hostile/Land/Airfield.png".format(_ISET),
    "a-h-G-I-B-O": "{}/Hostile/Land/Port.png".format(_ISET),
    "a-h-G-I-B-M": "{}/Hostile/Land/Military Base.png".format(_ISET),
    "a-f-P":       "{}/Friendly/Space/Satellite.png".format(_ISET),
    "a-f-G-U-C":   "{}/Friendly/Land/Unit.png".format(_ISET),
    "a-n-G-I-R":   "{}/Neutral/Land/Radio.png".format(_ISET),
    "a-n-G-E-S-R": "{}/Neutral/Land/Radar.png".format(_ISET),
    "a-f-G-E-S-R": "{}/Friendly/Land/Radar.png".format(_ISET),
    "a-h-G-E-S-R": "{}/Hostile/Land/Radar.png".format(_ISET),
}

def _extrapolate_pos(lat: float, lon: float, speed_ms: float,
                     heading_deg: float, dt_s: float) -> tuple[float, float]:
    d  = speed_ms * dt_s
    R  = 6_371_000.0
    az = math.radians(heading_deg)
    la = math.radians(lat)
    lo = math.radians(lon)
    la2 = math.asin(math.sin(la) * math.cos(d / R) +
                    math.cos(la) * math.sin(d / R) * math.cos(az))
    lo2 = lo + math.atan2(math.sin(az) * math.sin(d / R) * math.cos(la),
                          math.cos(d / R) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), shapes.wrap_lon(math.degrees(lo2))



def _mgrs_lines(lat: float, lon: float) -> list[str]:
    """Return MGRS at 1km / 100m / 10m / 1m precision as formatted strings."""
    if _MGRS is None:
        return []
    try:
        out = []
        for prec, label in ((2, "1km"), (3, "100m"), (4, "10m"), (5, "1m")):
            raw = _MGRS.toMGRS(lat, lon, MGRSPrecision=prec)
            m = _MGRS_RE.match(raw)
            if m:
                gzd, sq, en = m.groups()
                n   = len(en) // 2
                raw = "{} {} {} {}".format(gzd, sq, en[:n], en[n:])
            out.append("MGRS ({}): {}".format(label, raw))
        return out
    except Exception:
        return []


def _track_age(track: dict) -> str:
    """Return a human-readable age string like '(4s ago)' or '(1m 23s ago)'."""
    tod = track.get("tod_s")
    ts  = track.get("_ts")
    now = time.time()
    if tod is not None:
        now_dt  = datetime.now(tz=timezone.utc)
        now_tod = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second + now_dt.microsecond / 1e6
        age_s   = now_tod - float(tod)
        if age_s < -43200:
            age_s += 86400                       # past midnight; a radar clock a few seconds ahead of ours is just "0s ago"
    elif ts is not None:
        age_s = now - float(ts)
    else:
        return ""
    age_s = max(0.0, age_s)
    if age_s < 60:
        return "({:.0f}s ago)".format(age_s)
    elif age_s < 3600:
        return "({}m {}s ago)".format(int(age_s // 60), int(age_s % 60))
    else:
        return "({}h {}m ago)".format(int(age_s // 3600), int((age_s % 3600) // 60))


# Local wall-clock next to UTC on the stat cards: LOCAL_TIME_ZONE is an IANA name such as Europe/Vilnius. Unset = UTC only.
_LOCAL_TZ_NAME = (os.environ.get("LOCAL_TIME_ZONE") or "").strip()


def _local_clock_suffix(ts, lat=None, lon=None) -> str:
    """Local wall-clock next to UTC for stat cards, e.g. '  (17:32:07 EEST)'. Empty when LOCAL_TIME_ZONE is not set."""
    if ts is None or not _LOCAL_TZ_NAME:
        return ""
    try:
        local = datetime.fromtimestamp(float(ts), tz=ZoneInfo(_LOCAL_TZ_NAME))
        return "  ({} {})".format(local.strftime("%H:%M:%S"), local.strftime("%Z"))
    except Exception:
        return ""


def _ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# Fields the two layers compute with, read as text, or iterate. A foreign or relayed record can hold anything in them.
_NUMBER_FIELDS = frozenset("""_ts airspeed_ms alt_agl_m alt_km alt_m apparent_temperature_c azimuth_deg baro_vr_fpm beam_m cleared_fl cloud_cover_pct
    cog_deg collimation_az_deg collimation_rng_nm current_fl doppler_kt draft_m elevation_deg feels_like_c final_alt_ft geo_vr_fpm ground_speed_kts
    heading_deg ias_kt last_detection_ts lat_deg length_m lon_deg mach mag_hdg_deg online_since position_ce_m precipitation_mm
    pressure_hpa radar_clock_s radar_range_m radius_km range_nm relative_humidity_pct roll_deg rotation_s rssi_db rssi_dbfs
    sel_alt_fms_ft sel_alt_mcp_ft selected_alt_ft sog_ms speed_kts speed_ms sweep_azimuth_deg tas_kt temp_c temperature_c tod_accuracy_s
    tod_s track_angle_rate_degs track_deg track_sigma_h_ft track_sigma_x_nm track_sigma_y_nm vertical_rate_ms wind_dir_deg
    wind_direction_deg wind_gusts_ms wind_speed_kt wind_speed_ms""".split())
_TEXT_FIELDS = frozenset("""_src aircraft_stand aircraft_type antenna_type arm callsign cot_type echelon shape_color shape_style sidc tak_role tak_team type unit_type departure_icao destination destination_icao
    detection_type emergency_str emitter_category_str flight_gat flight_rules icao24 iff label mds_status name nav_status operating_as
    painted_as peer_icao24 peer_registration place_code place_name preprog_msg psr_polarization psr_status registration rvsm
    sat_name selected_alt_source sensor_name ship_name sid ssr_status star track_sensor transponder_status uas_manufacturer uas_model
    uas_registration_country uas_serial vertical_trend""".split())
_LIST_FIELDS = frozenset(("also_reported_by", "link_tech", "mlat_receivers"))
_AGE_FIELD = re.compile(r"(?:track|data)_age_\w+_s")


def drawable(track: dict) -> dict:
    """A copy of the track that can be drawn: a value of the wrong type costs that value, never the track."""
    out = identity.clean_text(dict(track))
    for key, value in list(out.items()):
        if key in _NUMBER_FIELDS or _AGE_FIELD.fullmatch(str(key)):
            if not (type(value) in (int, float) and math.isfinite(value)):
                value = finite.number(value)
        elif key in _TEXT_FIELDS:
            if not isinstance(value, str):
                value = str(value) if type(value) in (int, float) else None
        elif key in _LIST_FIELDS:
            value = [str(item) for item in value] if isinstance(value, list) else None
        elif key == "msg_counts":
            value = value if isinstance(value, dict) else None
        else:
            continue
        if value is None:
            del out[key]
        else:
            out[key] = value
    return out


def shape_cots(track: dict, cot_type: str, stale_s: float = COT_STALE_S) -> list:
    """CoT event for a track, below MAX_COT_BYTES: a zone polygon too big for TAK Server is simplified
    (Douglas-Peucker) to the most vertices that fit."""
    xml = track_to_cot(track, cot_type, stale_s=stale_s)
    geometry = track.get("geometry")
    if xml is None or len(xml.encode()) < MAX_COT_BYTES or not isinstance(geometry, dict) or geometry.get("type") != "Polygon":
        return [xml] if xml is not None else []
    from protocols.vendors.random.geo_simplify import simplify_ring
    ring = _ring(geometry["coordinates"])
    budget = int(len(ring) * MAX_COT_BYTES / len(xml.encode()))
    while budget >= 8:
        candidate = dict(track, geometry={"type": "Polygon", "coordinates": [simplify_ring(ring, budget)]})
        fitted = track_to_cot(candidate, cot_type, stale_s=stale_s)
        if fitted is not None and len(fitted.encode()) < MAX_COT_BYTES:
            return [fitted]
        budget = int(budget * 0.95)
    return []


def _uid(track: dict) -> str:
    # Use the stable radio identifier — source-agnostic so the same
    # aircraft/vessel reported by multiple APIs merges to one ATAK point.
    # Spelling too (identity.py): a peer's or an older edge's track may not have been cleaned when it was published.
    track = identity.normalize(dict(track))
    if track.get("track_generation") and track.get("uid") and not (track.get("icao24") or track.get("mmsi")):
        return "EFDI-UID-{}".format(str(track["uid"]).upper())      # a reused radar number: the new target must not take the old one's marker
    for key, id_prefix in (
        ("icao24",    "ICAO"),   # same address across ADS-B aggregators
        ("mmsi",      "MMSI"),   # same MMSI from all AIS feeds
        ("sat_id",    "SAT"),    # satellite catalogue number
        ("radar_id",  "RAD"),    # CAT-48 PSR track (no Mode-S) — SAC/SIC/track_num
        ("sensor_id", "SENS"),
        ("uid",       "UID"),
    ):
        v = track.get(key)
        if key == "sensor_id" and track.get("object_id") and track.get("uid"):
            continue             # a target that names its sensor (SAPIENT): by the sensor, all targets of one sensor were one marker
        if v:
            return "EFDI-{}-{}".format(id_prefix, str(v).upper())
    src = track.get("_src", "efdi")
    cs = str(track.get("callsign") or "").strip()
    if cs:
        return "EFDI-{}-{}".format(src, cs)
    return "EFDI-{}-{:.5f}-{:.5f}".format(src, finite.number(track.get("lat_deg")) or 0.0, finite.number(track.get("lon_deg")) or 0.0)


def _cot_uid(uid: str) -> str:
    # WinTAK 5.8 interpolates this value into a SQLite lookup without escaping.
    # Encode only at the wire boundary so source IDs still key our local state.
    return quote(str(uid), safe="-._~:")


def _callsign(track: dict, uid: str) -> str:
    """The name on the map (also the SitaWare layer's). A target a radar injects for a test, and one of ours playing the enemy, say so in front."""
    name = _plain_name(track, uid)
    if track.get("simulated") or track.get("test_target"):
        return name if re.match(r"SIM\b", name) else "SIM " + name
    return "EXERCISE " + name if track.get("exercise") else name


def _plain_name(track: dict, uid: str) -> str:
    # Named vessels, satellites, and sensors
    for key in ("name", "ship_name", "sat_name", "sensor_name"):
        v = track.get(key)
        if v and str(v).strip():
            return str(v).strip()
    # Aircraft label priority: REG > TRK-# > callsign
    reg       = (track.get("registration") or "").strip()
    atype     = (track.get("aircraft_type") or "").strip()
    # A decoder that only sets `label` (a decoder or bridge) still names its marker.
    cs        = (track.get("callsign") or track.get("label") or "").strip()
    track_num = track.get("track_num")
    if reg:
        label = reg
    elif track_num is not None:
        label = "TRK-{}".format(track_num)
    else:
        label = cs
    if label and atype:
        return "{} ({})".format(label, atype)
    if label:
        return label
    if atype:
        return atype
    # Other entity types
    place = (track.get("place_name") or "").strip()
    if place:
        return place
    mmsi = track.get("mmsi")
    if mmsi:
        return str(mmsi)
    return uid[-12:]


def _build_remarks_base(track: dict, cot_type: str) -> str:
    """Build a structured vertical key-value info panel for the ATAK callout bubble."""
    src    = track.get("_src", "?")
    parts  = cot_type.split("-")
    domain = parts[2] if len(parts) > 2 else "?"
    lines  = []

    def _row(label: str, value) -> None:
        if value not in (None, "", 0.0):
            lines.append("{}: {}".format(label, value))

    if domain == "A":   # ---- AIR ----------------------------------------
        ident_l = []; iff_l = []; kinem_l = []; radar_l = []; status_l = []

        def _sec(title, buf):
            if buf:
                lines.append("─── {} ───".format(title))
                lines.extend(buf)

        def _r(label, value, buf):
            if value not in (None, "", 0.0):
                buf.append("{}: {}".format(label, value))

        # ── IDENTITY ──
        cs_raw  = (track.get("callsign")      or "").strip().upper()
        atype   = (track.get("aircraft_type") or "").strip().upper()
        cs_disp = "{} ({})".format(cs_raw, atype) if cs_raw and atype else (cs_raw or atype or None)
        if track.get("track_num") is not None:
            _r("TRK (track #)", track["track_num"], ident_l)
        if cs_disp:
            ident_l.append("CS (callsign): {}".format(cs_disp))
        _r("REG (registration)",  (track.get("registration") or track.get("peer_registration") or "").strip().upper() or None, ident_l)
        _r("ICAO (hex address)",  (track.get("icao24") or track.get("peer_icao24") or "").strip().upper() or None, ident_l)
        _r("FLAG (country)",  track.get("origin_country"), ident_l)
        opr = (track.get("operating_as") or track.get("painted_as") or "").strip()
        _r("OPR (operator)",  opr or None, ident_l)
        _r("ROUTE",           track.get("route"),    ident_l)
        _r("UAV Type",        track.get("mav_type"), ident_l)
        _r("DRONE MAKER / MODEL", " / ".join(str(track[k]) for k in ("uas_manufacturer", "uas_model") if track.get(k)), ident_l)
        _r("DRONE SERIAL",    track.get("uas_serial"), ident_l)
        _r("DRONE COUNTRY",   track.get("uas_registration_country"), ident_l)

        # ── IFF / MODES ──
        m1 = track.get("mode1")
        if m1 is not None:
            m1_str = str(m1)
            label  = _MODE1_LABEL.get(m1_str.zfill(2))
            iff_l.append("MODE 1 (NATO MIL ID): {}{}".format(
                m1_str, " ({})".format(label) if label else ""))
        _r("MODE 2 (military code)", track.get("mode2"), iff_l)
        _r("MODE 3 (squawk)", track.get("squawk"), iff_l)
        if track.get("squawk_not_extracted"):
            iff_l.append("[SQUAWK NOT EXTRACTED]")
        iff = track.get("iff", "")
        if iff == "friendly":
            iff_l.append("MODE 4 (IFF): FRIENDLY")
        elif iff == "unknown":
            iff_l.append("MODE 4 (IFF): UNKNOWN")
        elif iff == "no_reply":
            iff_l.append("MODE 4 (IFF): NO REPLY")
        if track.get("mode5_active"):
            m5 = ["MODE 5 (secure IFF): ACTIVE"]
            if track.get("mode5_iff"):  m5.append("IFF OK")
            if track.get("mode5_data"): m5.append("DATA VALID")
            iff_l.append("  ".join(m5))
        sq_str = str(track.get("squawk") or "")
        if sq_str in _EMERGENCY_SQUAWK:
            iff_l.append("[!!! EMERGENCY: {} !!!]".format(_EMERGENCY_SQUAWK[sq_str]))
        if track.get("mil_emergency"):
            iff_l.append("[!!! MILITARY EMERGENCY !!!]")
        com = track.get("com_capability")
        if com:
            iff_l.append("COM (comms capability): level-{}{}".format(
                com, "  25ft altitude reporting" if track.get("altitude_25ft") else ""))
        lt = track.get("link_tech")
        if lt:
            iff_l.append("LINK (data link): {}".format(" / ".join(lt)))
        ec_str = track.get("emitter_category_str")
        if ec_str:
            iff_l.append("EMITTER (aircraft category): {}".format(ec_str))

        # ── KINEMATICS ──
        tod = track.get("tod_s")
        age = _track_age(track)
        lat = track.get("lat_deg"); lon = track.get("lon_deg")
        if tod is not None:
            h = int(tod // 3600) % 24; m = int((tod % 3600) // 60); s = tod % 60
            kinem_l.append("TOD (time of detection): {:02d}:{:02d}:{:04.1f} UTC  {}".format(h, m, s, age).rstrip())
        else:
            ts = track.get("_ts")
            if ts:
                kinem_l.append("TIME: {}{}  {}".format(
                    datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S UTC"),
                    _local_clock_suffix(ts, lat, lon), age).rstrip())
        if lat is not None: kinem_l.append("LAT (latitude): {:.5f}°".format(round(lat, 5)))
        if lon is not None: kinem_l.append("LON (longitude): {:.5f}°".format(round(lon, 5)))
        if lat is not None and lon is not None:
            kinem_l.extend(_mgrs_lines(lat, lon))
        hdg  = _course(track)
        roll = track.get("roll_deg")
        if roll is not None:
            kinem_l.append("HDG (heading): {}°   ROLL (bank angle): {:+.1f}°".format(int(hdg), roll))
        else:
            kinem_l.append("HDG (heading): {}°".format(int(hdg)))
        alt_m = _hae(track)
        if alt_m < 9_999_998:
            alt_ft = int(alt_m / 0.3048)
            alt_fl = "FL{:03d}".format(alt_ft // 100) if alt_ft > 1000 else "{} ft".format(alt_ft)
            h_src  = track.get("height_src")
            alt_line = "ALT (Altitude): {}  ({} ft / {} m)".format(alt_fl, alt_ft, int(alt_m))
            if h_src: alt_line += "  [{}]".format(h_src)
            kinem_l.append(alt_line)
        if track.get("alt_agl_m") is not None:
            kinem_l.append("HEIGHT ABOVE GROUND: {:.1f} m".format(track["alt_agl_m"]))
        baro_vr = track.get("baro_vr_fpm")
        geo_vr  = track.get("geo_vr_fpm")
        vr_ms   = track.get("vertical_rate_ms")
        vt = track.get("vertical_trend", "")
        if baro_vr is not None:
            vfpm = baro_vr; vms = baro_vr / 196.85
            vr_label = "V/S (vertical speed)"
        elif geo_vr is not None:
            vfpm = geo_vr; vms = geo_vr / 196.85
            vr_label = "V/S (geometric vertical speed)"
        elif vr_ms is not None:
            vfpm = int(float(vr_ms) * 196.85); vms = float(vr_ms)
            vr_label = "V/S (vertical speed)"
        else:
            vfpm = None; vr_label = "V/S (vertical speed)"
        if vfpm is not None:
            vs = "{}: {:+d} ft/min / {:+.1f} m/s".format(vr_label, round(vfpm), vms)
            kinem_l.append(vs + ("  ({})".format(vt.upper()) if vt else ""))
        elif vt:
            kinem_l.append("CDM (climb/descent mode): {}".format(vt.upper()))
        spd = _speed_ms(track)
        ias_mav = track.get("airspeed_ms")
        tas_kt  = track.get("tas_kt")
        ias_kt  = track.get("ias_kt")
        mach    = track.get("mach")
        if ias_mav is not None:
            kinem_l.append("AIRSPEED: {} kt / {} km/h".format(
                round(float(ias_mav) / 0.514444), round(float(ias_mav) * 3.6)))
        if tas_kt is not None:
            kinem_l.append("TAS (true airspeed): {} kt / {} km/h".format(int(tas_kt), int(tas_kt * 1.852)))
        if ias_kt is not None:
            kinem_l.append("IAS (indicated airspeed): {} kt / {} km/h".format(int(ias_kt), int(ias_kt * 1.852)))
        if spd:
            gs_kt = round(spd / 0.514444); gs_kmh = round(spd * 3.6)
            lbl = "GS (ground speed)" if (tas_kt or ias_kt or ias_mav) else "SPD (speed)"
            kinem_l.append("{}: {} kt / {} km/h".format(lbl, gs_kt, gs_kmh))
        if mach is not None:
            kinem_l.append("MACH (Mach number): {:.3f}".format(mach))
        # Magnetic heading (if differs from track by more than 2°)
        mag_hdg = track.get("mag_hdg_deg")
        if mag_hdg is not None:
            diff = abs(mag_hdg - hdg)
            if diff > 180: diff = 360 - diff
            if diff > 2:
                kinem_l.append("MAG HDG (magnetic heading): {}°".format(round(mag_hdg, 1)))
        # Doppler speed
        dop = track.get("doppler_kt")
        if dop is not None:
            kinem_l.append("DOPPLER (radial speed): {:+.0f} kt".format(dop))
        # Selected altitude — CAT-021 I021/146 (own native ADS-B item: one
        # value + a source label).
        sel_alt = track.get("selected_alt_ft")
        if sel_alt is not None:
            src_lbl = track.get("selected_alt_source", "")
            fl_lbl  = "FL{:03d}".format(int(abs(sel_alt) // 100)) if abs(sel_alt) > 1000 else "{} ft".format(sel_alt)
            kinem_l.append("SEL ALT (selected altitude): {}{}".format(
                fl_lbl, "  ({})".format(src_lbl) if src_lbl else ""))
        # CAT-048 I048/250 BDS 4,0 keeps MCP/FCU and FMS as two independent
        # fields instead (_cat48__decode_bds40) — a different item, so shown
        # as its own row(s) rather than folded into the one above.
        sel_mcp = track.get("sel_alt_mcp_ft")
        if sel_mcp is not None:
            fl_lbl = "FL{:03d}".format(int(abs(sel_mcp) // 100)) if abs(sel_mcp) > 1000 else "{} ft".format(sel_mcp)
            kinem_l.append("SEL ALT MCP/FCU (selected altitude): {}".format(fl_lbl))
        sel_fms = track.get("sel_alt_fms_ft")
        if sel_fms is not None:
            fl_lbl = "FL{:03d}".format(int(abs(sel_fms) // 100)) if abs(sel_fms) > 1000 else "{} ft".format(sel_fms)
            kinem_l.append("SEL ALT FMS (selected altitude): {}".format(fl_lbl))
        fin_alt = track.get("final_alt_ft")
        if fin_alt is not None:
            fl_lbl = "FL{:03d}".format(int(abs(fin_alt) // 100)) if abs(fin_alt) > 1000 else "{} ft".format(fin_alt)
            kinem_l.append("FINAL ALT (target altitude): {}".format(fl_lbl))
        # Wind / temperature from ADS-B met
        ws = track.get("wind_speed_kt"); wd = track.get("wind_dir_deg"); tc = track.get("temp_c")
        if ws is not None or wd is not None:
            parts = []
            if wd is not None: parts.append("{}°".format(int(wd)))
            if ws is not None: parts.append("{} kt".format(round(ws, 1)))
            line = "WIND: {}".format(" / ".join(parts))
            if tc is not None: line += "  TEMP: {}°C".format(round(tc, 1))
            kinem_l.append(line)
        elif tc is not None:
            kinem_l.append("TEMP: {}°C".format(round(tc, 1)))
        # Track angle rate
        tar = track.get("track_angle_rate_degs")
        if tar is not None and abs(tar) >= 0.05:
            kinem_l.append("TURN RATE: {:+.2f} °/s".format(tar))

        # ── RADAR ──
        rng = track.get("range_nm"); azm = track.get("azimuth_deg")
        if rng is not None:
            radar_l.append("RNG (range): {} nm / {} km   AZM (azimuth): {}°".format(
                round(rng, 1), round(rng * 1.852, 1), round(azm or 0, 1)))
        rssi = track.get("rssi_db")
        if rssi is None:
            rssi = track.get("rssi_dbfs")
        if rssi is not None: radar_l.append("RSSI (signal strength): {} dBFS".format(rssi))
        ssr_amp = track.get("ssr_amplitude_dbm"); psr_amp = track.get("psr_amplitude_dbm")
        sig_amp = track.get("signal_amplitude_dbm")
        if psr_amp is not None or ssr_amp is not None:
            amp_parts = []
            if psr_amp is not None: amp_parts.append("PSR (primary radar): {} dBm".format(psr_amp))
            if ssr_amp is not None: amp_parts.append("SSR (secondary radar): {} dBm".format(ssr_amp))
            radar_l.append("AMPLITUDE — {}".format("  ".join(amp_parts)))
        elif sig_amp is not None:
            radar_l.append("AMPLITUDE (signal): {} dBm".format(sig_amp))
        # Track quality / accuracy
        sx = track.get("track_sigma_x_nm"); sh = track.get("track_sigma_h_ft")
        shdg = track.get("track_sigma_heading_deg")  # CAT-048 I048/210 SIGH
        if sx is not None or sh is not None or shdg is not None:
            acc_parts = []
            if sx is not None:
                sy = track.get("track_sigma_y_nm")
                acc_parts.append("±{:.3f} nm".format(max(sx, sy) if sy is not None else sx))
            if sh is not None: acc_parts.append("±{} ft".format(sh))
            if shdg is not None: acc_parts.append("±{}° hdg".format(shdg))
            radar_l.append("ACC (position accuracy): {}".format("  ".join(acc_parts)))
        nac_p = track.get("nac_p"); nic = track.get("nic"); nac_v = track.get("nac_v")
        if nac_p is not None or nic is not None or nac_v is not None:
            ads_acc = []
            if nac_p is not None: ads_acc.append("NACp={}".format(nac_p))
            if nic   is not None: ads_acc.append("NIC={}".format(nic))
            if nac_v is not None: ads_acc.append("NACv={}".format(nac_v))
            radar_l.append("ADS-B ACC (ADS-B accuracy): {}".format("  ".join(ads_acc)))
        # Track update ages (CAT-062 I062/290)
        ages = []
        for sensor_key, label in (("psr","PSR"),("ssr","SSR"),("ads","ADS"),("mds","MDS"),
                                   ("es","ES"),("vdl","VDL"),("uat","UAT"),
                                   ("lop","LOP"),("mlt","MLT")):
            v = track.get("track_age_{}_s".format(sensor_key))
            if v is not None: ages.append("{}: {}s".format(label, round(v, 1)))
        if ages: radar_l.append("AGE — {}".format("  ".join(ages)))
        data_ages = []
        for _dk, _dl in (("psr","PSR"),("ssr","SSR"),("mds","MDS"),("ads_b","ADS-B"),("es","ES"),("vdl4","VDL4"),("uat","UAT")):
            v = track.get("data_age_{}_s".format(_dk))
            if v is not None: data_ages.append("{}: {}s".format(_dl, round(v, 1)))
        if data_ages: radar_l.append("DATA AGE — {}".format("  ".join(data_ages)))
        sac_t = track.get("sac"); sic_t = track.get("sic")
        if rng is not None and sac_t is not None:
            radar_l.append("SITE (SAC/SIC): {}/{}".format(sac_t, sic_t))
        det_type = track.get("detection_type")
        if det_type:
            radar_l.append("DET (detection type): {}".format(
                _DETECTION_TYPE_LABEL.get(det_type, det_type.upper())))
        trk_sensor = track.get("track_sensor")
        if trk_sensor and trk_sensor != "combined":
            radar_l.append("SENSOR (tracker source): {}".format(trk_sensor.upper()))
        if track.get("radar_id"):
            radar_l.append("RDR (radar ID): {}".format(track["radar_id"]))
        pol = track.get("psr_polarization"); chan = track.get("ssr_channel")
        if pol or chan:
            pol_parts = []
            if pol:  pol_parts.append("PSR POL (polarisation): {}".format(pol.upper()))
            if chan: pol_parts.append("SSR CH (channel): {}".format(chan))
            radar_l.append("  ".join(pol_parts))
        tod_acc = track.get("tod_accuracy_s")
        if tod_acc is not None:
            radar_l.append("TOD ACC (time accuracy): ±{:.4f}s".format(tod_acc))
        mlat_rx = track.get("mlat_receivers")
        if mlat_rx:
            radar_l.append("MLAT (receivers): {}".format(", ".join(str(r) for r in mlat_rx)))
        # Enrich with live CAT-34 sensor status if available
        if sac_t is not None:
            with _radar_status_lock:
                rs = _radar_status.get("{}-{}".format(sac_t, sic_t or 0))
            if rs:
                parts = []
                for k, lbl in (("psr_status","PSR"),("ssr_status","SSR"),("mds_status","MDS")):
                    v = rs.get(k, "")
                    if v and v not in ("", "not_present", "not_operational"):
                        parts.append("{}: {}".format(lbl, v[:4].upper()))
                if parts: radar_l.append("  ".join(parts))
                if rs.get("sys_nogo"): radar_l.append("[SENSOR DEGRADED]")
                ae = rs.get("collimation_az_deg"); re = rs.get("collimation_rng_nm")
                if ae is not None and re is not None and (abs(ae) > 0.001 or abs(re) > 0.001):
                    radar_l.append("CAL (calibration error): AZ {:+.3f}°  RNG {:+.3f} nm".format(ae, re))

        # ── STATUS ──
        if track.get("spi"):
            status_l.append("[⚠ SPI (special position ident)]")
        sense = track.get("acas_ra_sense")
        if sense:
            status_l.append("[⚠ TCAS/ACAS RA (collision avoidance): {}]".format(sense))
        elif track.get("acas_ra_active"):
            status_l.append("[⚠ TCAS/ACAS (collision avoidance) ACTIVE]")
        em_str = track.get("emergency_str")
        if em_str:
            status_l.append("[⚠ EMERGENCY: {}]".format(em_str))
        if track.get("msaw"):         status_l.append("[MSAW (minimum safe altitude warning)]")
        if track.get("squawk_garbled"): status_l.append("[SQUAWK GARBLED]")
        if track.get("on_ground"):    status_l.append("[ON GROUND]")
        if track.get("is_military"):  status_l.append("[MILITARY]")
        if track.get("track_ghost"):     status_l.append("[GHOST TARGET]")
        if track.get("track_tentative"): status_l.append("[TENTATIVE]")
        if track.get("track_end"):       status_l.append("[TRACK END]")
        # Different categories that decode a coasting flag at all name it
        # differently (CAT-010 "coasting", CAT-011 "coasting", CAT-015
        # "coasted_position"/"coasted_height", CAT-017 "coasted") — none of
        # them literally "track_coasting", so this never fired. None of
        # those categories are enabled on this deployment (only 34/48/62
        # are), so currently dormant either way — fixed for whenever one is.
        if track.get("coasting") or track.get("coasted") \
                or track.get("coasted_position"):
            status_l.append("[COASTING]")
        if track.get("track_begin"):     status_l.append("[TRACK START]")
        if track.get("amalgamated"):     status_l.append("[AMALGAMATED]")
        if track.get("track_manoeuvre"): status_l.append("[MANOEUVRE]")
        if track.get("track_doubtful"):  status_l.append("[TRACK DOUBTFUL]")
        if track.get("field_monitor"):   status_l.append("[FIELD MONITOR]")
        if track.get("supported_by_neighbour_node"): status_l.append("[SUPPORTED BY NEIGHBOUR NODE]")
        if track.get("slant_range_correction"):       status_l.append("[SLANT RANGE CORRECTED]")
        if track.get("_extrap"):         status_l.append("[DEAD RECKONED]")
        xp_stat = track.get("transponder_status")
        if xp_stat:                    status_l.append("XPDR (transponder): {}".format(xp_stat.upper()))
        ant = track.get("antenna_type")
        if ant:                        status_l.append("ANT (sensor type): {}".format(ant.upper()))
        if track.get("simulated"):     status_l.append("[SIMULATED TARGET]")
        if track.get("test_target"):   status_l.append("[TEST TARGET]")
        if track.get("extended_range"):status_l.append("[EXTENDED RANGE]")
        if track.get("mil_ident"):     status_l.append("[MIL IDENT]")
        if track.get("in_trouble"):    status_l.append("[IN TROUBLE]")
        pmsg = track.get("preprog_msg")
        if pmsg:
            status_l.append("[MSG: {}]".format(pmsg.upper().replace("_", " ")))
        status_l.append("SRC (data source): {}".format(_shown_source(src)))

        # ── FLIGHT PLAN ──
        fp_l = []
        fp_cs    = track.get("fp_callsign")
        ac_type  = (track.get("aircraft_type") or "").strip().upper() or None
        wtc      = track.get("wake_turb_cat")
        dep      = (track.get("departure_icao") or "").strip() or None
        dst      = (track.get("destination_icao") or "").strip() or None
        cfl      = track.get("cleared_fl")
        ctl      = track.get("current_fl")
        sid      = (track.get("sid")  or "").strip() or None
        star     = (track.get("star") or "").strip() or None
        stand    = (track.get("aircraft_stand") or "").strip() or None
        if fp_cs or ac_type:
            line = []
            if fp_cs:   line.append("FLT (flight id): {}".format(fp_cs))
            if ac_type: line.append("TYPE (aircraft): {}".format(ac_type))
            if wtc:     line.append("WTC (wake turbulence): {}".format(wtc))
            fp_l.append("  ".join(line))
        if dep or dst:
            fp_l.append("DEP (departure): {} → DST (destination): {}".format(dep or "----", dst or "----"))
        if sid or star:
            fp_l.append("SID (departure proc): {}  STAR (arrival proc): {}".format(sid or "--", star or "--"))
        if cfl is not None:
            fp_l.append("CFL (cleared level): FL{:03d}".format(int(cfl)))
        if ctl is not None:
            fp_l.append("CTL (current level): FL{:03d}".format(int(ctl)))
        if stand:
            fp_l.append("STAND (aircraft stand): {}".format(stand))
        fr_str = track.get("flight_rules"); gat_str = track.get("flight_gat")
        rvsm_s = track.get("rvsm")
        fp_cat = "  ".join(filter(None, [fr_str, gat_str,
                                          ("RVSM: " + rvsm_s) if rvsm_s else None,
                                          "[HIGH PRIORITY]" if track.get("high_priority") else None]))
        if fp_cat: fp_l.append(fp_cat)

        _sec("IDENTITY",   ident_l)
        _sec("IFF / MODES", iff_l)
        _sec("KINEMATICS", kinem_l)
        _sec("RADAR",      radar_l)
        _sec("FLIGHT PLAN", fp_l)
        _sec("STATUS",     status_l)

    elif domain == "S":  # ---- SEA ----------------------------------------
        def _sec(title, buf):
            if buf:
                lines.append("─── {} ───".format(title))
                lines.extend(buf)
        ident_l = []; kinem_l = []; status_l = []

        # IDENTITY
        lat = track.get("lat_deg"); lon = track.get("lon_deg")
        ts = track.get("_ts")
        if ts:
            age = _track_age(track)
            ident_l.append("TIME: {}{}  {}".format(
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S UTC"),
                _local_clock_suffix(ts, lat, lon), age).rstrip())
        _r = lambda lbl, v, b: b.append("{}: {}".format(lbl, v)) if v not in (None, "", 0.0) else None
        _r("NAME", (track.get("ship_name") or "").strip() or None, ident_l)
        _r("MMSI", track.get("mmsi"), ident_l)
        _r("IMO",  track.get("imo"),  ident_l)
        _r("CALL", (track.get("callsign") or "").strip().upper() or None, ident_l)
        _r("TYPE", track.get("ship_type"), ident_l)
        _r("FLAG", track.get("flag") or track.get("origin_country") or None, ident_l)
        _r("DEST", (track.get("destination") or "").strip() or None, ident_l)
        _r("ETA",  track.get("eta"), ident_l)
        length = track.get("length_m"); beam = track.get("beam_m")
        if length:
            _r("DIM", "{} × {} m".format(int(length), int(beam)) if beam else "{} m".format(int(length)), ident_l)
        if track.get("draft_m"):
            ident_l.append("DRAFT: {} m".format(round(float(track["draft_m"]), 1)))

        # KINEMATICS
        if lat is not None: kinem_l.append("LAT: {:.5f}°".format(round(lat, 5)))
        if lon is not None: kinem_l.append("LON: {:.5f}°".format(round(lon, 5)))
        if lat is not None and lon is not None:
            kinem_l.extend(_mgrs_lines(lat, lon))
        hdg = track.get("heading_deg"); cog = track.get("cog_deg")
        if hdg is not None and cog is not None and abs(hdg - cog) > 5:
            kinem_l.append("HDG: {}° (bow)   COG: {}° (track)".format(int(hdg), int(cog)))
        else:
            kinem_l.append("COG: {}°".format(int(cog or hdg or 0)))
        sog = _speed_ms(track)
        if sog:
            kinem_l.append("SOG: {} kt / {} km/h".format(
                round(sog / 0.514444, 1), round(sog * 3.6, 1)))
        nav = track.get("nav_status", "").replace("_", " ")
        if nav: kinem_l.append("STATUS: {}".format(nav))
        nav_key = track.get("nav_status", "").lower().replace(" ", "_")
        if nav_key in _DISTRESS_NAV:
            status_l.append("[!!! DISTRESS: {} !!!]".format(nav.upper()))
        status_l.append("SRC: {}".format(src))

        _sec("IDENTITY",   ident_l)
        _sec("KINEMATICS", kinem_l)
        _sec("STATUS",     status_l)

    elif domain == "P":  # ---- SPACE / SATELLITE ---------------------------
        def _sec(title, buf):
            if buf:
                lines.append("─── {} ───".format(title))
                lines.extend(buf)
        ident_l = []; kinem_l = []

        lat = track.get("lat_deg"); lon = track.get("lon_deg")
        ts = track.get("_ts")
        if ts:
            age = _track_age(track)
            ident_l.append("TIME: {}{}  {}".format(
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S UTC"),
                _local_clock_suffix(ts, lat, lon), age).rstrip())
        _r = lambda lbl, v, b: b.append("{}: {}".format(lbl, v)) if v not in (None, "", 0.0) else None
        _r("NORAD", track.get("sat_id") or track.get("sensor_id") or track.get("norad_id"), ident_l)
        _r("NAME",  track.get("sat_name") or track.get("name"), ident_l)

        if lat is not None: kinem_l.append("LAT: {:.5f}°".format(round(lat, 5)))
        if lon is not None: kinem_l.append("LON: {:.5f}°".format(round(lon, 5)))
        if lat is not None and lon is not None:
            kinem_l.extend(_mgrs_lines(lat, lon))
        el = track.get("elevation_deg"); az = track.get("azimuth_deg")
        if el is not None and az is not None:
            kinem_l.append("ELEV: {}°   AZIM: {}°".format(round(float(el), 1), round(float(az), 1)))
        elif el is not None: kinem_l.append("ELEV: {}°".format(round(float(el), 1)))
        alt_km = track.get("alt_km")
        if alt_km is None:
            raw_m = _hae(track)
            alt_km = raw_m / 1000.0 if raw_m < 9_999_998 else None
        if alt_km is not None:
            kinem_l.append("ALT: {} km ({} m)".format(
                round(float(alt_km)), int(float(alt_km) * 1000)))
        spd = _speed_ms(track)
        if spd:
            kinem_l.append("SPD: {} km/s ({} km/h)".format(
                round(spd / 1000, 2), round(spd * 3.6)))
        kinem_l.append("SRC: {}".format(src))

        _sec("IDENTITY",   ident_l)
        _sec("KINEMATICS", kinem_l)

    else:                # ---- GROUND / ENV -------------------------------
        def _sec(title, buf):
            if buf:
                lines.append("─── {} ───".format(title))
                lines.extend(buf)
        _r = lambda lbl, v, b: b.append("{}: {}".format(lbl, v)) if v not in (None, "", 0.0) else None

        lat = track.get("lat_deg"); lon = track.get("lon_deg")
        ts = track.get("_ts")
        if ts:
            age      = _track_age(track)
            time_str = ("{}{}  {}".format(
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S UTC"),
                _local_clock_suffix(ts, lat, lon), age)).rstrip()
        else:
            time_str = None

        if track.get("sensor_type") == "radar":   # ---- RADAR SENSOR SITE ----
            sensor_l = []; status_l = []; calib_l = []; stats_l = []
            # Show wall-clock update time (use _ts, not radar's local tod_s)
            ts_r = track.get("_ts")
            if ts_r:
                age_r = time.time() - float(ts_r)
                if age_r < 60:
                    age_str = "({:.0f}s ago)".format(age_r)
                else:
                    age_str = "({}m {}s ago)".format(int(age_r // 60), int(age_r % 60))
                sensor_l.append("TIME: {}{}  {}".format(
                    datetime.fromtimestamp(float(ts_r), tz=timezone.utc).strftime("%H:%M:%S UTC"),
                    _local_clock_suffix(ts_r, lat, lon), age_str))
            # Show radar's own clock (may differ from UTC due to local timezone)
            radar_clk = track.get("radar_clock_s")
            if radar_clk is not None:
                h = int(radar_clk // 3600) % 24; m = int((radar_clk % 3600) // 60); s = radar_clk % 60
                sensor_l.append("RADAR CLOCK: {:02d}:{:02d}:{:04.1f}".format(h, m, s))
            # Online duration
            first = track.get("online_since")
            if first is not None:
                up_s = time.time() - float(first)
                if up_s < 3600:
                    up_str = "{}m {:02d}s".format(int(up_s // 60), int(up_s % 60))
                else:
                    up_str = "{}h {:02d}m".format(int(up_s // 3600), int((up_s % 3600) // 60))
                sensor_l.append("ONLINE: {}".format(up_str))
            sac = track.get("sac"); sic = track.get("sic")
            if sac is not None: sensor_l.append("SAC/SIC: {}/{}".format(sac, sic))
            nm = track.get("sensor_name")
            if nm: sensor_l.append("NAME: {}".format(nm))
            if lat is not None: sensor_l.append("LAT: {:.5f}°".format(round(lat, 5)))
            if lon is not None: sensor_l.append("LON: {:.5f}°".format(round(lon, 5)))
            if lat is not None and lon is not None:
                sensor_l.extend(_mgrs_lines(lat, lon))
            rot = track.get("rotation_s")
            if rot: sensor_l.append("ROTATION: {}s/rev  ({:.1f} RPM)".format(
                round(rot, 1), 60.0 / rot))
            # Coverage ring — label its provenance so a configured instrumented
            # maximum is never mistaken for measured, terrain-limited coverage.
            rng_m = track.get("radar_range_m")
            try:
                cov_km = float(rng_m) / 1000.0 if rng_m else 0.0
            except (TypeError, ValueError):
                cov_km = 0.0
            if cov_km > 0:
                rsrc = track.get("radar_range_source")
                if rsrc == "configured":
                    note = "  (configured instrumented max — not terrain/target coverage)"
                elif rsrc == "advertised":
                    note = "  (advertised by radar, I034/100)"
                else:
                    note = ""
                sensor_l.append("COVERAGE: {:.0f} km{}".format(cov_km, note))
            # STATUS
            for k, lbl in (("psr_status","PSR"), ("ssr_status","SSR"), ("mds_status","MODE-S")):
                v = track.get(k)
                if v: status_l.append("{}: {}".format(lbl, v.upper().replace("_"," ")))
            if track.get("sys_nogo"):        status_l.append("[SYSTEM DEGRADED]")
            if track.get("sys_ovl_rdp"):     status_l.append("[RDP OVERLOAD]")
            if track.get("sys_ovl_xmt"):     status_l.append("[TX OVERLOAD]")
            if track.get("sys_tsv_invalid"): status_l.append("[TIME SOURCE INVALID]")
            rdp_red = track.get("rdp_reduction_level")
            xmt_red = track.get("xmt_reduction_level")
            if rdp_red: status_l.append("RDP REDUCTION LEVEL: {}".format(rdp_red))
            if xmt_red: status_l.append("TX REDUCTION LEVEL: {}".format(xmt_red))
            status_l.append("SRC: {}".format(src))
            # CALIBRATION
            ae = track.get("collimation_az_deg"); re = track.get("collimation_rng_nm")
            if ae is not None: calib_l.append("AZ ERROR:  {:+.4f}°".format(ae))
            if re is not None: calib_l.append("RNG ERROR: {:+.4f} nm".format(re))
            # STATISTICS
            count_lbl = {"psr":"PSR","ssr":"SSR","psr_ssr":"PSR+SSR","all":"ALL",
                         "mode5":"MODE-5","mil_id":"MIL ID"}
            for typ, cnt in sorted((track.get("msg_counts") or {}).items()):
                stats_l.append("{}: {} tracks".format(count_lbl.get(typ, typ.upper()), cnt))
            _sec("SENSOR",      sensor_l)
            _sec("STATUS",      status_l)
            _sec("CALIBRATION", calib_l)
            _sec("STATISTICS",  stats_l)

        elif track.get("sensor_type") == "acoustic":   # ---- ACOUSTIC SENSOR SITE ----
            sensor_l = []; alert_l = []
            if time_str: sensor_l.append("TIME: {}".format(time_str))
            nm = track.get("sensor_name")
            if nm: sensor_l.append("NAME: {}".format(nm))
            if lat is not None: sensor_l.append("LAT: {:.5f}°".format(round(lat, 5)))
            if lon is not None: sensor_l.append("LON: {:.5f}°".format(round(lon, 5)))
            if lat is not None and lon is not None:
                sensor_l.extend(_mgrs_lines(lat, lon))
            sensor_l.append("SRC: {}".format(src))
            last_det = track.get("last_detection_ts")
            if last_det:
                age = time.time() - float(last_det)
                if age <= _SENSOR_ALERT_HOT_S:
                    alert_l.append("[⚠ ACTIVE DETECTION — {:.0f}s ago]".format(age))
                elif age <= _SENSOR_ALERT_WARM_S:
                    alert_l.append("[COOLING DOWN — last detection {:.0f}s ago]".format(age))
                audio_url = track.get("last_detection_audio_url")
                if audio_url:
                    alert_l.append("AUDIO: {}".format(audio_url))
            _sec("SENSOR", sensor_l)
            _sec("ALERT",  alert_l)

        elif src == "meteo-lt":   # WEATHER
            place = (track.get("place_name") or track.get("place_code") or src).upper()
            ident_l = []; env_l = []
            if time_str: ident_l.append("TIME: {}".format(time_str))
            ident_l.append("STATION: {}".format(place))
            if lat is not None: ident_l.append("LAT: {:.5f}°".format(round(lat, 5)))
            if lon is not None: ident_l.append("LON: {:.5f}°".format(round(lon, 5)))
            if lat is not None and lon is not None:
                ident_l.extend(_mgrs_lines(lat, lon))
            t = track.get("temperature_c"); ft = track.get("apparent_temperature_c") or track.get("feels_like_c")
            if t is not None:
                feels = "  (feels {} °C)".format(round(float(ft), 1)) if ft is not None else ""
                env_l.append("TEMP: {} °C{}".format(round(float(t), 1), feels))
            rh = track.get("relative_humidity_pct")
            if rh is not None: env_l.append("HUMIDITY: {}%".format(int(rh)))
            ws = track.get("wind_speed_ms"); wd = track.get("wind_direction_deg")
            wg = track.get("wind_gusts_ms")
            if ws is not None:
                wind = "WIND: {} m/s".format(round(float(ws), 1))
                if wd is not None: wind += "  {}°".format(int(wd))
                if wg is not None: wind += "  (gusts {} m/s)".format(round(float(wg), 1))
                env_l.append(wind)
            p = track.get("pressure_hpa")
            if p is not None: env_l.append("PRESSURE: {} hPa".format(round(float(p), 1)))
            cc = track.get("cloud_cover_pct")
            if cc is not None: env_l.append("CLOUD: {}%".format(int(cc)))
            pr = track.get("precipitation_mm")
            if pr is not None and float(pr) > 0:
                env_l.append("PRECIP: {} mm".format(round(float(pr), 1)))
            env_l.append("SRC: {}".format(src))
            _sec("WEATHER",     ident_l)
            _sec("CONDITIONS",  env_l)

        else:                      # vehicles and other ground entities
            ident_l = []; kinem_l = []
            if time_str: ident_l.append("TIME: {}".format(time_str))
            _r("CALL", (track.get("callsign") or "").strip().upper() or None, ident_l)
            if track.get("_src") in ("nffi", "ffi"):       # a friendly-force track from a partner C2 (SitaWare) by NFFI or FFI
                _r("FEED", {"nffi": "NFFI", "ffi": "FFI (APP-11 Ed D)"}[track["_src"]], ident_l)
                origin = " / ".join(str(p) for p in (track.get("source_system"), track.get("source_subsystem")) if p)
                _r("SOURCE", origin or None, ident_l)
            if lat is not None: ident_l.append("LAT: {:.5f}°".format(round(lat, 5)))
            if lon is not None: ident_l.append("LON: {:.5f}°".format(round(lon, 5)))
            if lat is not None and lon is not None:
                ident_l.extend(_mgrs_lines(lat, lon))
            if track.get("alt_m") is not None:
                altitude_m = float(track["alt_m"])
                kinem_l.append("ALT: {} ft / {} m".format(
                    round(altitude_m / 0.3048), round(altitude_m)
                ))
            spd = _speed_ms(track)
            if spd:
                kinem_l.append("HDG: {}°".format(int(_course(track))))
                kinem_l.append("SPD: {} kt / {} km/h".format(
                    round(spd / 0.514444, 1), round(spd * 3.6, 1)))
            _r("POSITION SOURCE", track.get("position_source"), kinem_l)
            _r("ALTITUDE SOURCE", track.get("altitude_source"), kinem_l)
            if track.get("ce_m") is not None:
                kinem_l.append("POSITION ACCURACY: {} m CE".format(track["ce_m"]))
            if track.get("le_m") is not None:
                kinem_l.append("VERTICAL ACCURACY: {} m LE".format(track["le_m"]))
            if track.get("battery_pct") is not None:
                kinem_l.append("BATTERY: {}%".format(track["battery_pct"]))
            if track.get("remarks"):
                kinem_l.append("REMARKS: {}".format(track["remarks"]))
            kinem_l.append("SRC: {}".format(src))
            _sec("IDENTITY",   ident_l)
            _sec("KINEMATICS", kinem_l)
    return "\n".join(lines)


_DERIVED_TEXT = {"sapient": "SAPIENT", "json": "generic JSON", "geojson": "GeoJSON", "camera-sites": "a camera site list"}


def _build_remarks(track: dict, cot_type: str) -> str:
    """The remarks text, plus a line when this object was translated from a feed that was already a common format (details of the original may
    be missing). Also used by the SitaWare layer, so both C2s show it."""
    text = _build_remarks_base(track, cot_type)
    if track.get("exercise"):
        text = "[EXERCISE]\n" + text
    also = track.get("also_reported_by")
    if also:
        line = "ALSO REPORTED BY: {} (merged into this marker)".format(", ".join(str(a) for a in also))
        if track.get("position_ce_m"):
            line += "; position combined from all reports, error {:.0f} m".format(float(track["position_ce_m"]))
        text = (text + "\n" + line) if text else line
    derived = track.get("derived")
    if derived:
        note = "DERIVED from {}: not the original feed".format(_DERIVED_TEXT.get(str(derived), str(derived)))
        text = (text + "\n" + note) if text else note
    return text


# One altitude for both C2s: the first field that holds a finite number, zero included. Datum: the geometric ones are WGS84 ellipsoid
# heights, what CoT `hae` and NVG `z` mean. The rest are barometric, radar or unstated heights, sent only when there is no geometric one.
_ALTITUDE_FIELDS = (
    ("geo_alt_m", 1.0, "geometric WGS84"),
    ("alt_geom_ft", 0.3048, "geometric WGS84"),
    ("baro_alt_m", 1.0, "barometric"),
    ("alt_baro_ft", 0.3048, "barometric"),
    ("alt_3d_ft", 0.3048, "radar 3D"),       # CAT-048 I048/110
    ("mode_c_alt_ft", 0.3048, "barometric"),  # CAT-048 I048/100 Gillham: a radar with no I048/090 flight level
    ("alt_ft", 0.3048, "reported"),
    ("alt_m", 1.0, "reported"),
    ("alt_km", 1000.0, "reported"),           # satellites
)


def altitude(track: dict) -> tuple[float, str] | None:
    """(metres, kind of height) of a track, or None."""
    for key, scale, label in _ALTITUDE_FIELDS:
        number = finite.number(track.get(key))
        if number is not None:
            return round(number * scale, 1), label
    return None


def _hae(track: dict) -> float:
    found = altitude(track)
    return found[0] if found else 9999999.0


def _ce(track: dict) -> float:
    """Circular position error (CoT `ce`), meters — the radius TAK draws the
    uncertainty ring at. Real per-track accuracy where a category decodes
    one; CoT's own "unknown" sentinel otherwise, never a guess."""
    for key in ("position_uncertainty_m",  # CAT-205 I205/110/150 — already circular
                "position_accuracy_m",     # CAT-021 I021/090 NACp -> EPU, ADS-B
                "ce_m"):                   # CoT
        v = track.get(key)
        if v is None:
            continue
        try:
            number = float(v)
        except (TypeError, ValueError, OverflowError):
            number = None
        if number is not None and math.isfinite(number) and number >= 0:
            return round(number, 1)
    for x_key, y_key, scale in (
        ("sigma_x_m", "sigma_y_m", 1.0),            # CAT-010 I010/500
        ("track_sigma_x_nm", "track_sigma_y_nm", 1852.0),  # CAT-048 I048/210
    ):
        sx, sy = track.get(x_key), track.get(y_key)
        if sx is None or sy is None:
            continue
        try:
            radius = math.hypot(float(sx) * scale, float(sy) * scale)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(radius) and radius >= 0:
            return round(radius, 1)
    return 9999999.0


def _le(track: dict) -> float:
    """Linear (vertical) position error (CoT `le`), meters."""
    for key in ("height_accuracy_m",   # CAT-011 I011/500, CAT-020 I020/500
                "le_m"):               # CoT
        number = finite.number(track.get(key))
        if number is not None and number >= 0:
            return round(number, 1)
    return 9999999.0


def _speed_ms(track: dict) -> float:
    for key, scale in (
        ("speed_ms",        1.0),
        ("ground_speed_kts", 0.514444),  # generic ADS-B source
        ("speed_kts",        0.514444),  # generic knots-based source fallback
        ("sog_ms",           1.0),       # AIS
    ):
        v = track.get(key)
        if v is not None:
            try:
                number = float(v) * scale
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number) and number >= 0:
                return round(number, 2)
    return 0.0


def _course(track: dict) -> float:
    for key in ("heading_deg", "track_deg", "cog_deg"):  # cog_deg = AIS
        v = track.get(key)
        if v is not None:
            try:
                number = float(v)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number):
                return round(number % 360.0, 1)
    return 0.0


DELETE_STALE_S = 20.0


def _delete_point_cot(uid: str, ts: float | None = None, link_type: str = "a-u-G") -> str:
    """Standard CoT "delete point" event (type t-x-d-d) — tells a TAK client
    to remove the marker for this uid immediately, whatever its real type
    was. Deliberately position-independent (dummy 0,0 point, already-stale
    timestamp): ATAK/WinTAK act on uid+type for this specific message, which
    is why it works for a bare {"uid", "_delete": true} tombstone that never
    carries a real lat/lon at all — unlike track_to_cot(), which requires one."""
    # Sent now and stale 20 s later, as ATAK/iTAK send their own deletes: a delete that is already stale on arrival (stale = start, or
    # the time of an older sample) was dropped by ATAK and iTAK, so a SitaWare drawing deleted there stayed in TAK. `ts` is
    # kept for the callers and not used.
    now = time.time()
    uid = _cot_uid(uid)
    event = ET.Element("event", {
        "version": "2.0",
        "uid":     uid,
        "type":    "t-x-d-d",
        "how":     "h-g-i-g-o",
        "time":    _ts(now),
        "start":   _ts(now),
        "stale":   _ts(now + DELETE_STALE_S),
    })
    ET.SubElement(event, "point", {"lat": "0.0", "lon": "0.0", "hae": "0.0", "ce": "9999999.0", "le": "9999999.0"})
    detail = ET.SubElement(event, "detail")
    ET.SubElement(detail, "link", {"relation": "p-p", "uid": uid, "type": link_type})
    ET.SubElement(detail, "__forcedelete")      # ATAK/WinTAK remove drawing-tool shapes only on a forced delete
    return '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(event, encoding="unicode")


def _argb(alpha: int, rgb: int) -> int:
    value = (alpha << 24) | rgb
    return value - (1 << 32) if value & 0x80000000 else value


# Zone fill opacity follows the level (below); the style (zone / wash / country) differs by outline.
_FILL_ALPHA = 0x66            # 40%: red
# Fill opacity rises with the level: lowest (white) 20%, yellow and orange 35%, red 40%. History: fills of 10-20% showed as outlines only in WinTAK,
# which was a stale WinTAK database, not the fill value (the stored fillColor was right: seen in the TAK database); the values were raised to
# 30/50/35/70% and put back to these once "Clear content" in WinTAK fixed the drawing, because the raised ones were too strong.
# SitaWare's renderer shows the same value stronger, so its NVG fills keep their own 10-20%.
_LEVEL_ALPHA = {"white": 0x33, "yellow": 0x59, "orange": 0x59, "red": _FILL_ALPHA}   # white 20%, yellow 35%, orange 35%, red 40%

# track["shape_color"] -> (stroke, translucent fill) for Polygon zones.
_SHAPE_COLORS = {
    "red":    (_argb(0xFF, 0xFF2020), _argb(_LEVEL_ALPHA["red"], 0xFF2020)),
    "orange": (_argb(0xFF, 0xFF8C00), _argb(_LEVEL_ALPHA["orange"], 0xFF8C00)),
    "yellow": (_argb(0xFF, 0xFFD000), _argb(_LEVEL_ALPHA["yellow"], 0xFFD000)),
    "white":  (_argb(0xCC, 0xFFFFFF), _argb(_LEVEL_ALPHA["white"], 0xFFFFFF)),
}


# shape_style "wash": an area fill with a thin faint outline, drawn behind the real zones (oblast fills).
_WASH_COLORS = {
    "red":    (_argb(0x55, 0xFF2020), _argb(_LEVEL_ALPHA["red"], 0xFF2020)),
    "orange": (_argb(0x55, 0xFF8C00), _argb(_LEVEL_ALPHA["orange"], 0xFF8C00)),
    "yellow": (_argb(0x55, 0xFFD000), _argb(_LEVEL_ALPHA["yellow"], 0xFFD000)),
    # The lowest level ("monitored", no alert) is a faint fill only: hundreds of thin white district outlines over a
    # satellite map read as a web of dotted lines, which SitaWare's map does not show.
    "white":  (_argb(0x00, 0xFFFFFF), _argb(_LEVEL_ALPHA["white"], 0xFFFFFF)),
}


# shape_style "country": a standing country status (Belarus, Russia) - a stronger outline than a
# wash so the country edge reads at country scale on a satellite basemap.
_COUNTRY_COLORS = {
    "red":    (_argb(0xB0, 0xFF2020), _argb(_LEVEL_ALPHA["red"], 0xFF2020)),
    "orange": (_argb(0xB0, 0xFF8C00), _argb(_LEVEL_ALPHA["orange"], 0xFF8C00)),
}


# shape_style "border": a country outline with no fill, drawn over its regions: red for an aggressor state, blue for NATO and Ukraine.
_BORDER_COLORS = {
    "red":  (_argb(0xFF, 0xFF2020), 0),
    "blue": (_argb(0xFF, 0x004990), 0),  # NATO flag blue
}


# shape_style "trail": the path a threat has flown, drawn as an open line behind its marker.
_TRAIL_COLORS = {
    "orange": (_argb(0xCC, 0xFF8C00), 0),
    "red":    (_argb(0xCC, 0xFF2020), 0),
}


_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _opacity(value) -> float:
    """A drawing's opacity, clamped to 0-1; opaque when it is not a number."""
    number = finite.number(value)
    return 1.0 if number is None else max(0.0, min(1.0, number))


def _width(value) -> float:
    """A drawing's stroke width, clamped to 1-8; 2 when it is not a number."""
    number = finite.number(value)
    return 2.0 if number is None else max(1.0, min(8.0, number))


def _overlay_style(track: dict) -> tuple[int, int, str]:
    """(stroke, fill, stroke weight) of a shape_style "overlay" track: a partner's own drawing (an NVG import),
    drawn in the colours it came with instead of EFDI's warning levels. Strict: a colour is `#RRGGBB`, an opacity is
    0-1 and a width 1-8, anything else falls back to a neutral grey outline with no fill."""
    def colour(value, opacity) -> int:
        if not isinstance(value, str) or not _HEX_COLOR.match(value):
            return 0
        return _argb(round(_opacity(opacity) * 255), int(value[1:], 16))
    stroke = colour(track.get("shape_stroke"), track.get("shape_stroke_opacity", 1)) or _argb(0xCC, 0xB0B8C0)
    fill = colour(track.get("shape_fill"), track.get("shape_fill_opacity", 0.2))
    return stroke, fill, "{:.1f}".format(_width(track.get("shape_stroke_width", 2)))


def _shape_colors(track: dict) -> dict:
    return {"wash": _WASH_COLORS, "country": _COUNTRY_COLORS, "border": _BORDER_COLORS, "trail": _TRAIL_COLORS}.get(
        track.get("shape_style"), _SHAPE_COLORS)


def _vertices(coordinates) -> list:
    """The usable [lon, lat] pairs of a coordinate list; anything else is dropped."""
    out = []
    for coordinate in coordinates[:MAX_SHAPE_POINTS] if isinstance(coordinates, list) else []:
        if isinstance(coordinate, (list, tuple)) and len(coordinate) >= 2:
            x_lon, y_lat = finite.number(coordinate[0]), finite.number(coordinate[1])
            if x_lon is not None and y_lat is not None and -180 <= x_lon <= 180 and -90 <= y_lat <= 90:
                out.append([x_lon, y_lat])
    return out


def _ring(coordinates) -> list:
    """The closed outer ring of Polygon coordinates, or [] when it encloses nothing (fewer than three usable corners)."""
    points = _vertices(coordinates[0]) if isinstance(coordinates, list) and coordinates else []
    if points and points[0] != points[-1]:
        points.append(points[0])
    return points if len(points) >= 4 else []


# The outline of an area that came with no colour: its side's.
_SIDE_STROKES = {"n": _argb(0xFF, 0x00A400), "u": _argb(0xFF, 0xFFD700)}


def track_to_cot(track: dict, cot_type: str, stale_s: float = COT_STALE_S) -> str | None:
    if track.get("type") in ("nvg_text", "nvg_mark"):
        cot_type = "b-m-p-s-m"      # a SitaWare Text Area or tactical point: a TAK spot marker with its name, not a unit symbol
    track = drawable(track)
    lat = track.get("lat_deg")
    lon = track.get("lon_deg")
    if lat is None or lon is None:
        return None

    try:
        lat = float(lat)
        lon = float(lon)
        now = float(track.get("_ts", time.time()))
        stale_s = float(stale_s)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if not math.isfinite(now):
        now = time.time()
    if not math.isfinite(stale_s) or stale_s <= 0:
        return None
    stale = now + stale_s
    source_uid = _uid(track)
    uid   = _cot_uid(source_uid)
    cs    = _callsign(track, source_uid)

    event = ET.Element("event", {
        "version": "2.0",
        "uid":     uid,
        "type":    cot_type,
        "how":     "m-g",
        "time":    _ts(now),
        "start":   _ts(now),
        "stale":   _ts(stale),
    })
    # CoT event classification/handling marking. `access` is a real CoT 2.0
    # attribute (MITRE Event-PUBLIC.xsd: free-form string, "who has access to
    # this event... unrestricted, nato, army, coalition"). `caveat` is NOT —
    # confirmed against the real schema, which has no such attribute and
    # rejects any not in its defined list; every event this function has ever
    # emitted with a caveat set was schema-invalid until this fix. The schema
    # defines no separate caveat field at all, so a caveat rides in the same
    # free-form `access` string rather than inventing a non-existent one.
    access_parts = [str(track[key]) for key in ("classification", "classification_caveat")
                    if track.get(key)]
    if access_parts:
        event.set("access", " ".join(access_parts))
    ET.SubElement(event, "point", {
        "lat": str(round(lat, 6)),
        "lon": str(round(lon, 6)),
        "hae": str(_hae(track)),
        "ce":  str(_ce(track)),
        "le":  str(_le(track)),
    })
    detail = ET.SubElement(event, "detail")
    # Provenance marker for bidirectional C2 gateways. TAK Server sends a
    # client's own CoT back on its receive stream; a TAK reader keeps that raw
    # frame for audit but does not normalize this exact fabric-export copy.
    # This avoids a C2 feedback loop without filtering unrelated UID prefixes.
    ET.SubElement(detail, "efdi", {"role": "fabric-export"})
    # Shapes. ATAK/WinTAK draw an area only as a drawing-tool event (type u-d-f, one <link point="lat,lon,hae"> per vertex) and ignore
    # <shape><polygon>. A shape with nothing usable to draw leaves the event as the marker it is.
    circle_drawn = False
    geometry = track.get("geometry")
    if isinstance(geometry, dict):
        geometry_type = geometry.get("type")
        coordinates = geometry.get("coordinates")
        style = track.get("shape_style")
        # A friendly or hostile object with an area of no stated colour or style stays its own symbol: an area must not replace a target.
        keeps_symbol = not (track.get("shape_color") or style) and cot_type.startswith(("a-f-", "a-h-"))
        if geometry_type == "Circle" and not keeps_symbol:
            centre = _vertices([geometry.get("center")]) or [[lon, lat]]
            radius_km = finite.number(geometry.get("radius_km")) or 0.0
            circle = shapes.ellipse_ring(centre[0][0], centre[0][1], radius_km * 1000, radius_km * 1000)
            if circle:
                geometry_type, coordinates, circle_drawn = "Polygon", [circle], True
        ring, line = [], []
        if geometry_type == "LineString" and style == "border" and len(_vertices(coordinates)) >= 2:
            # A border is one line. WinTAK drew it as a row of dashes when sent open and drew the closed polygon
            # outlines before it as continuous lines, so the line goes out and back as a ring with no area: stroke only.
            geometry_type, ring = "Polygon", _vertices(coordinates) + _vertices(coordinates)[-2::-1]
        elif geometry_type == "Polygon":
            ring = [] if keeps_symbol else _ring(coordinates)
        elif geometry_type == "LineString" and style in ("trail", "overlay"):
            line = _vertices(coordinates)
            line = line if len(line) >= 2 else []
        elif geometry_type in ("LineString", "MultiLineString"):
            lines = coordinates if geometry_type == "MultiLineString" else [coordinates]
            points = _vertices(lines[0]) if isinstance(lines, list) and lines else []
            if len(points) >= 2:
                element = ET.SubElement(ET.SubElement(detail, "shape"), "line")
                for x_lon, y_lat in points:
                    # `ce`/`le` are required on every CoT `point` (CoT 2.0 XSD), not just the event's own.
                    ET.SubElement(element, "point", {"lat": str(round(y_lat, 6)), "lon": str(round(x_lon, 6)),
                                                     "hae": str(_hae(track)), "ce": str(_ce(track)), "le": str(_le(track))})
        if ring or line:
            event.set("type", "u-d-f")
            event.set("how", "h-e")       # drawn shapes are "human entered"; some clients skip m-g ones
            for x_lon, y_lat in ring or line:
                ET.SubElement(detail, "link", {"point": "{},{},{}".format(round(y_lat, 6), round(x_lon, 6), _hae(track))})
            # Drawing-tool colours (ARGB as signed int32); without them every zone draws in the client default.
            fill = 0
            if style == "overlay":
                stroke, fill, weight = _overlay_style(track)
                fill = fill if ring else 0
            elif line:                    # a trail
                stroke, weight = _TRAIL_COLORS.get(track.get("shape_color"), _TRAIL_COLORS["orange"])[0], "2.0"
            elif track.get("shape_color") in _shape_colors(track):
                stroke, fill = _shape_colors(track)[track["shape_color"]]
                weight = "4.0" if style == "border" and track.get("shape_color") == "red" else {
                    "wash": "1.0", "country": "2.0", "border": "3.0"}.get(style, "3.0")
            else:
                stroke, weight = _SIDE_STROKES.get(cot_type.split("-")[1] if cot_type.startswith("a-") else "", _argb(0xCC, 0xB0B8C0)), "2.0"
            if style == "border":
                # Hundreds of border lines each drew their own centre dot in WinTAK; ask the client to draw no
                # label or centre marker for them. A guess from ATAK's drawing-tool details: check in WinTAK after "Clear content".
                ET.SubElement(detail, "labels_on", {"value": "false"})
                ET.SubElement(detail, "hideLabel")
            ET.SubElement(detail, "__shapeExtras", {"cpvis": "false", "editable": "false"})
            ET.SubElement(detail, "strokeColor", {"value": str(stroke)})
            ET.SubElement(detail, "strokeWeight", {"value": weight})
            ET.SubElement(detail, "color", {"value": str(stroke)})      # iTAK/ATAK read the shape colour here
            ET.SubElement(detail, "fillColor", {"value": str(fill)})
    # Custom marker art is opt-in because it is not portable across clients.
    # ATAK reads <usericon b64image>, but WinTAK does not resolve an icon from
    # b64image alone (it wants an iconsetpath into an installed iconset). The
    # marker then draws as a featureless black diamond, and hovering it throws
    # System.NullReferenceException in CotMapMarker.OnHoverChanged because the
    # icon it dereferences was never resolved. Without the element, both clients
    # fall back to the MIL-STD symbol implied by the event type, which always
    # renders. The icons themselves are fine — 25 valid 32x32 RGBA PNGs.
    if _USERICON_ENABLED:
        icon_b64 = _COT_ICON_B64.get(cot_type)
        if icon_b64:
            ET.SubElement(detail, "usericon", {"b64image": icon_b64})
    if track.get("type") in ("nvg_text", "nvg_mark"):
        # A bare b-m-p-s-m drew as iTAK's default yellow spot icon. Name the spot-map icon: a text is a label with no
        # icon (ATAK's "Label" spot), a tactical point a dot in its affiliation colour.
        argb = -1 if track["type"] == "nvg_text" else _overlay_style(track)[0]
        icon = "LABEL" if track["type"] == "nvg_text" else str(argb)
        ET.SubElement(detail, "usericon", {"iconsetpath": "COT_MAPPING_SPOTMAP/b-m-p-s-m/" + icon})
        ET.SubElement(detail, "color", {"argb": str(argb)})
    ET.SubElement(detail, "contact", {"callsign": cs})
    spd_cot = _speed_ms(track)
    crs_cot = _course(track)
    ET.SubElement(detail, "track", {
        "speed":  str(spd_cot),
        "course": str(crs_cot),
    })
    sweep_az = track.get("sweep_azimuth_deg")
    try:
        rng = int(float(track.get("radar_range_m") or 0))
    except (TypeError, ValueError, OverflowError):
        rng = 0
    if not 0 < rng <= 1_000_000:
        rng = 0
    if sweep_az is not None and rng:
        # Radar dish sweep: narrow 5° beam rotating around the site
        ET.SubElement(detail, "sensor", {
            "vfov": "1", "fov": "5", "hfov": "5",
            "range": str(rng),
            "azimuth": str(int(round(float(sweep_az)))),
            "model": "Generic", "ranges": "0",
            "type": "radar",
            "displayMagneticReference": "0",
            "stockTool": "false",
        })
    elif track.get("sensor_type") == "radar" and rng:
        # Static radar site: show full 360° coverage circle
        ET.SubElement(detail, "sensor", {
            "vfov": "90", "fov": "360", "hfov": "360",
            "range": str(rng),
            "azimuth": "0",
            "model": "Generic", "ranges": "0",
            "type": "radar",
            "displayMagneticReference": "0",
            "stockTool": "false",
        })
    elif not circle_drawn and track.get("radius_km", 0) > 0:
        # GPS jamming / EW threat area — render as a threat circle
        threat_range_m = int(float(track["radius_km"]) * 1000)
        ET.SubElement(detail, "sensor", {
            "vfov": "90", "fov": "360", "hfov": "360",
            "range": str(threat_range_m),
            "azimuth": "0",
            "model": "Generic", "ranges": "0",
            "type": "radar",
            "displayMagneticReference": "0",
            "stockTool": "false",
        })
    # Anything that merely MOVES used to get a <sensor> too — an airliner, a
    # car or other moving contact claimed to be a 360° radar with range="0". That
    # is wrong on its face (a moving contact is not a sensor) and a zero-range
    # sensor cone is a degenerate shape for a client to draw. <sensor> is now
    # emitted only for things that actually sense.
    ET.SubElement(detail, "remarks").text = _build_remarks(track, cot_type)
    snapshot_url = track.get("snapshot_url")
    if isinstance(snapshot_url, str) and snapshot_url.startswith("https://") \
            and len(snapshot_url) <= 2048:
        ET.SubElement(detail, "link", {
            "url": snapshot_url,
            "type": "image/jpeg",
            "relation": "r-u",
        })

    # Last: nothing nested (a list joined into the remarks) may carry what XML or UTF-8 cannot.
    return identity.XML_FORBIDDEN.sub("", '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(event, encoding="unicode"))


# ---------------------------------------------------------------------------
# Zenoh → CoT callbacks
# ---------------------------------------------------------------------------

def _track_stale_s(track: dict, default: float) -> float:
    """A publisher may ask for a longer stale time for something it re-sends rarely (zones,
    unit markers, border lines re-sent every 30 min); anything not a number between 1 s and 3 h is ignored."""
    try:
        wanted = float(track.get("stale_s"))
    except (TypeError, ValueError):
        return default
    return wanted if math.isfinite(wanted) and 1 <= wanted <= 10800 else default


