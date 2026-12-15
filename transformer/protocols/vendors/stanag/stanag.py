#!/usr/bin/env python3
"""STANAG protocol codecs: NATO STANAG interfaces <-> track records.

One file per the repo's protocol convention: every STANAG variant EFDI speaks
lives here, each a prefix-namespaced section with its decoder and encoder.
The file is pure: bytes in, tracks out. It opens no session, socket or key;
translator/ does all I/O, from the route files beside this one
(stanag_4586/4607/4609/5516.route.json), which pick the variant through the
`variant` option handed to new_decoder().

  4586  STANAG 4586 UAS VSM/CUCS telemetry   (stream of frames; keepalive)
  4607  STANAG 4607 / NATO GMTI ground radar  (one packet per message)
  4609  STANAG 4609 / MISB KLV video metadata (one KLV packet per message)
  5516  STANAG 5516 / Link 16 JREAP-C         (one PDU per message)

Run:
  venv/bin/python3 translator/main.py stanag4586 | stanag4607 | stanag4609 | stanag5516
"""

from __future__ import annotations

import struct
import time

# ============================================================================
# STANAG 4586 — UAS VSM/CUCS telemetry
#
# Connects to a UAV Vehicle Specific Module (VSM) as a Control and
# Communications Subsystem (CUCS), receives vehicle telemetry, and publishes
# each vehicle's position to the EFDI Zenoh fabric.
#
# The public NATO material does not define the edition- and VSM-specific
# binary wire profile. The historical EFDI layout below is therefore disabled
# unless STANAG4586_PROFILE=legacy_ed3_approx is explicitly selected after
# checking it against the target VSM ICD. It must not be treated as generic
# STANAG 4586.
#
# Legacy deployment framing:
#   Offset  Size  Field
#   0       2     Message Type (uint16 LE)
#   2       2     Message Size (uint16 LE, total bytes including header)
#   4       2     Instance Number (uint16 LE)
#   6       N     Message body
#
# Legacy deployment message types (verify against your VSM):
#   0x4001  VSM Heartbeat    — liveness, capabilities
#   0x4002  CUCS Heartbeat   — we send this to keep the connection alive
#   0x0001  Vehicle Operating States — lat/lon/alt/heading/speed
#
# IMPORTANT: Message type numbers and body field offsets vary between STANAG
# 4586 editions (2, 3, 4). Verify against the documentation for your specific
# UAV ground station before connecting to live equipment.
#
# Config is the route's (stanag_4586.route.json): STANAG4586_HOST / STANAG4586_PORT (the VSM), STANAG4586_PROFILE.
# ============================================================================

_4586_HEARTBEAT_S   = 5

# Historical deployment constants. They are not asserted to be universal.
_4586_MSG_VSM_HEARTBEAT  = 0x4001
_4586_MSG_CUCS_HEARTBEAT = 0x4002
_4586_MSG_VEHICLE_STATE  = 0x0001   # Vehicle Operating States

_4586_HEADER_SIZE = 6
_4586_MAX_FRAME_BYTES = 1_048_576
_4586_SUPPORTED_PROFILE = "legacy_ed3_approx"


def _4586_require_profile(profile: str) -> None:
    if (profile or "").strip() != _4586_SUPPORTED_PROFILE:
        raise ValueError(
            "STANAG 4586 wire layouts are edition/VSM-profile specific. "
            "Set STANAG4586_PROFILE={} only after validating this legacy layout "
            "against the deployed VSM ICD.".format(_4586_SUPPORTED_PROFILE)
        )


def _4586_build_header(msg_type: int, body_len: int, instance: int = 1) -> bytes:
    total = _4586_HEADER_SIZE + body_len
    return struct.pack("<HHH", msg_type, total, instance)


def _4586_build_cucs_heartbeat(instance: int = 1) -> bytes:
    # Historical body: CUCS ID (uint16), timestamp (uint32), capabilities (uint8).
    body = struct.pack("<HIB", instance, int(time.time()) & 0xFFFFFFFF, 0x01)
    return _4586_build_header(_4586_MSG_CUCS_HEARTBEAT, len(body)) + body


def _4586_decode_vehicle_state(body: bytes, instance: int) -> dict | None:
    """Decode MSG_VEHICLE_STATE body.

    Field layout (Ed.3 Annex B, approximate — verify against your VSM):
      Offset  Size  Type     Field
      0       8     float64  Latitude (degrees)
      8       8     float64  Longitude (degrees)
      16      8     float64  Altitude MSL (metres)
      24      8     float64  Altitude AGL (metres)
      32      8     float64  Heading (degrees)
      40      8     float64  Ground speed (m/s)
      48      8     float64  Vertical speed (m/s)
      56      4     float32  Fuel remaining (0.0-1.0)
      60      1     uint8    Vehicle mode
    """
    if len(body) < 56:
        return None
    try:
        lat, lon, alt_msl, alt_agl, heading, speed, vspeed = \
            struct.unpack_from("<ddddddd", body)
    except struct.error:
        return None

    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None

    track = {
        "_ts":        time.time(),
        "_src":       "STANAG 4586",
        "uid":        "stanag_4586-vsm-{}".format(instance),
        "vsm_instance": instance,
        "callsign":   "UAV-VSM-{}".format(instance),
        "lat_deg":    round(lat, 6),
        "lon_deg":    round(lon, 6),
        "alt_m":      round(alt_msl, 1),
    }
    if -1000 <= alt_agl <= 100_000:
        track["alt_agl_m"] = round(alt_agl, 1)
    if abs(heading) <= 360:
        track["heading_deg"] = round(heading % 360, 1)
    if speed >= 0:
        track["speed_ms"] = round(speed, 2)
    if abs(vspeed) < 1000:
        track["vertical_rate_ms"] = round(vspeed, 2)
    if len(body) >= 60:
        fuel = struct.unpack_from("<f", body, 56)[0]
        if 0.0 <= fuel <= 1.0:
            track["fuel_pct"] = round(fuel * 100, 1)
    return track


def _4586_encode_vehicle_state(track: dict, instance: int | None = None) -> bytes | None:
    """One MSG_VEHICLE_STATE message (header + body), the reverse of `_4586_decode_vehicle_state` for the same legacy layout: latitude, longitude, altitude
    MSL, altitude AGL, heading, ground speed, vertical speed as float64 and, when `fuel_pct` is given, the fuel float32. `alt_agl_m`, `heading_deg`, `speed_ms` and
    `vertical_rate_ms` are written as 0 when absent (the layout has no 'missing' marker). None for a position outside range or without an altitude."""
    try:
        lat, lon, alt = float(track["lat_deg"]), float(track["lon_deg"]), float(track.get("alt_m", track.get("geo_alt_m")))
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    number = int(instance if instance is not None else track.get("vsm_instance", 1))
    if not 0 <= number <= 0xFFFF:
        return None
    body = struct.pack("<ddddddd", lat, lon, alt, float(track.get("alt_agl_m", 0.0)), float(track.get("heading_deg", 0.0)) % 360,
                       float(track.get("speed_ms", 0.0)), float(track.get("vertical_rate_ms", 0.0)))
    if track.get("fuel_pct") is not None:
        body += struct.pack("<f", float(track["fuel_pct"]) / 100.0) + b"\x00"
    return _4586_build_header(_4586_MSG_VEHICLE_STATE, len(body), number) + body


def _4586_recv_message_from_bytes(frame: bytes) -> tuple[int, int, bytes]:
    if len(frame) < _4586_HEADER_SIZE:
        raise ValueError("short STANAG 4586 frame")
    msg_type, total_size, instance = struct.unpack_from("<HHH", frame)
    if total_size != len(frame):
        raise ValueError("STANAG 4586 frame length mismatch")
    return msg_type, instance, frame[_4586_HEADER_SIZE:]


def _4586_split_frames(buffer: bytearray) -> list[bytes]:
    """Take the complete frames off a byte stream (resynchronising one byte at a time on an impossible length)."""
    frames = []
    while len(buffer) >= _4586_HEADER_SIZE:
        total_size = struct.unpack_from("<H", buffer, 2)[0]
        if total_size < _4586_HEADER_SIZE or total_size > _4586_MAX_FRAME_BYTES:
            del buffer[0]
            continue
        if len(buffer) < total_size:
            break
        frames.append(bytes(buffer[:total_size]))
        del buffer[:total_size]
    return frames


class _4586_Decoder:
    """One VSM stream. The profile is an explicit opt-in (see the section comment); without it the route does not start."""

    keepalive_s = _4586_HEARTBEAT_S
    encode = staticmethod(_4586_encode_vehicle_state)

    def __init__(self, options: dict) -> None:
        _4586_require_profile(options.get("profile", ""))

    split_frames = staticmethod(_4586_split_frames)

    def keepalive(self) -> bytes:
        """What a CUCS sends the VSM every keepalive_s seconds to keep the connection."""
        return _4586_build_cucs_heartbeat()

    def decode(self, frame: bytes, origin: str) -> list:
        msg_type, instance, body = _4586_recv_message_from_bytes(frame)
        if msg_type != _4586_MSG_VEHICLE_STATE:
            return []                                    # heartbeats and messages this profile does not read
        track = _4586_decode_vehicle_state(body, instance)
        return [(track, {})] if track else []


# ============================================================================
# STANAG 4607 — NATO GMTI (Ground Moving Target Indicator) Format
#
# Binary, packet/segment-oriented format for ground-radar moving-target
# reports (the "ASTERIX equivalent" for GMTI radar — AGS/JSTARS-class
# platforms). The primary STANAG text is NATO-restricted, same situation as
# 4586's VSM ICD; unlike 4586 there is no vendor-specific ambiguity here,
# because Wireshark ships a real, actively-maintained open-source dissector
# (GPL-2.0-or-later) for this exact wire format. That dissector — not this
# project's memory of the format — is the source for every byte offset and
# scale factor below; see docs/references/stanag/STANAG.md for the exact
# fetched URL and what was cross-checked.
#
# The STANAG defines the message, not the bearer: real deployments carry it
# over TCP, UDP, or a tactical data link depending on installation, so — like
# 4609 — this decodes whatever complete packets a bridge has already placed
# on .../raw/stanag_4607/**; it never owns a socket itself.
#
# Packet = 32-byte header + one or more segments (1-byte type + 4-byte size
# + payload). Segments implemented: Mission(1), Dwell(2) — including every
# Target Report inside it, one NormalizedTrack each — Job Definition(5), and
# Platform Location(13). Unknown segment types are skipped by their declared
# size rather than guessed.
#
# Target Report's Delta Latitude/Longitude (2-byte, compact alternative to
# the 4-byte absolute lat/lon) has no resolved scale even in the reference
# dissector itself — it displays the raw signed integer with no unit
# conversion. Kept exactly that way here: raw ints, not a guessed formula.
# A track's lat_deg/lon_deg is only ever set from the absolute Hi-Res
# Latitude/Longitude fields, which do have a confirmed formula.
# ============================================================================

_4607_MISSION_SEGMENT = 1
_4607_DWELL_SEGMENT = 2
_4607_JOB_DEFINITION_SEGMENT = 5
_4607_PLATFORM_LOCATION_SEGMENT = 13

# D-numbers are STANAG 4607's own field numbers (Table 2-4 Dwell Segment /
# Table 2-6 Target Report), not bit positions — the existence-mask bit
# location for each is m*8+n per the format's own mapping figure, exactly as
# the reference dissector defines it (packet-stanag4607.c's D-prefixed
# macros).
_4607_D = {  # dwell-segment existence mask: field name -> bit offset in the 64-bit mask
    "scale_lat": 6 * 8 + 7, "scale_lon": 6 * 8 + 6, "unc_along": 6 * 8 + 5,
    "unc_cross": 6 * 8 + 4, "unc_alt": 6 * 8 + 3, "track": 6 * 8 + 2,
    "speed": 6 * 8 + 1, "vert_velocity": 6 * 8 + 0, "track_unc": 5 * 8 + 7,
    "speed_unc": 5 * 8 + 6, "vv_unc": 5 * 8 + 5, "plat_heading": 5 * 8 + 4,
    "plat_pitch": 5 * 8 + 3, "plat_roll": 5 * 8 + 2, "sensor_heading": 4 * 8 + 5,
    "sensor_pitch": 4 * 8 + 4, "sensor_roll": 4 * 8 + 3, "mdv": 4 * 8 + 2,
}
_4607_D32 = {  # target-report existence mask: field name -> bit offset
    "index": 4 * 8 + 1, "lat": 4 * 8 + 0, "lon": 3 * 8 + 7,
    "delta_lat": 3 * 8 + 6, "delta_lon": 3 * 8 + 5, "height": 3 * 8 + 4,
    "radial": 3 * 8 + 3, "wrap": 3 * 8 + 2, "snr": 3 * 8 + 1,
    "classification": 3 * 8 + 0, "prob": 2 * 8 + 7, "unc_slant": 2 * 8 + 6,
    "unc_cross": 2 * 8 + 5, "unc_height": 2 * 8 + 4, "unc_radial": 2 * 8 + 3,
    "tag_app": 2 * 8 + 2, "tag_entity": 2 * 8 + 1, "section": 2 * 8 + 0,
}

_4607_SENSOR_TYPES = {
    0: "unidentified", 1: "other", 2: "hisar", 3: "astor",
    4: "rotary_wing_radar", 5: "global_hawk_sensor", 6: "horizon", 7: "apy-3",
    8: "apy-6", 9: "apy-8_lynx_i", 10: "radarsat2", 11: "asars-2a",
    12: "tesar", 13: "mp-rtip", 14: "apg-77", 15: "apg-79", 16: "apg-81",
    17: "apy-6v1", 18: "spy-i_lynx_ii", 19: "sidm", 20: "limit",
    21: "tcar_ags_a321", 22: "lsrs_sensor", 23: "ugs_single_sensor",
    24: "ugs_cluster_sensor", 25: "imaster_gmti", 26: "an/zpy-1_starlite",
    27: "vader", 255: "no_statement",
}
_4607_RADAR_MODES = {
    0: "unspecified", 1: "mti", 2: "hrr", 3: "uhrr", 4: "hur", 5: "fti",
}
_4607_TARGET_CLASSES = {
    0: "no_info_live", 1: "tracked_vehicle_live", 2: "wheeled_vehicle_live",
    3: "rotary_wing_aircraft_live", 4: "fixed_wing_aircraft_live",
    5: "stationary_rotator_live", 6: "maritime_live", 7: "beacon_live",
    8: "amphibious_live", 9: "person_live", 10: "vehicle_live",
    11: "animal_live", 12: "large_multi_return_land_live",
    13: "large_multi_return_maritime_live", 126: "other_live",
    127: "unknown_live", 128: "no_info_simulated",
    129: "tracked_vehicle_simulated", 130: "wheeled_vehicle_simulated",
    131: "rotary_wing_aircraft_simulated", 132: "fixed_wing_aircraft_simulated",
    133: "stationary_rotator_simulated", 134: "maritime_simulated",
    135: "beacon_simulated", 136: "amphibious_simulated",
    137: "person_simulated", 138: "vehicle_simulated", 139: "animal_simulated",
    140: "large_multi_return_land_simulated",
    141: "large_multi_return_maritime_simulated", 143: "tagging_device",
    254: "other_simulated", 255: "unknown_simulated",
}


def _4607_sa32(raw: int) -> float:
    """Signed Angle, 32-bit: latitude, degrees/2^30, range ~-90..+90."""
    return (raw / (1 << 30)) * 45.0


def _4607_ba32(raw: int) -> float:
    """Binary Angle, 32-bit unsigned: longitude, degrees/2^30 * 90, 0..360;
    normalized to -180..180 to match every other category's lon_deg."""
    deg = (raw / (1 << 30)) * 90.0
    return deg - 360.0 if deg > 180.0 else deg


def _4607_sa16(raw: int) -> float:
    return (raw / (1 << 14)) * 90.0


def _4607_ba16(raw: int) -> float:
    return (raw / (1 << 14)) * 90.0


def _4607_centimeters(raw: int) -> float:
    return raw / 100.0


def _4607_decimeters(raw: int) -> float:
    return raw / 10.0


def _4607_kilometers(raw: int) -> float:
    return raw / 128.0


def _4607_speed_mmps(raw: int) -> float:
    return raw / 1000.0


def _4607_speed_centi(raw: int) -> float:
    return raw / 100.0


def _4607_speed_deci(raw: int) -> float:
    return raw / 10.0


def _4607_millisec(raw: int) -> float:
    return raw / 1000.0


def _4607_s16(b: bytes) -> int: return struct.unpack(">h", b)[0]
def _4607_u16(b: bytes) -> int: return struct.unpack(">H", b)[0]
def _4607_s32(b: bytes) -> int: return struct.unpack(">i", b)[0]
def _4607_u32(b: bytes) -> int: return struct.unpack(">I", b)[0]


def _4607_decode_header(data: bytes) -> dict | None:
    """32-byte packet header. Returns None if the buffer is too short."""
    if len(data) < 32:
        return None
    return {
        "edition": chr(data[0]), "version": chr(data[1]),
        "packet_size": _4607_u32(data[2:6]),
        "nationality": data[6:8].decode("ascii", "replace"),
        "security_classification": data[8],
        "security_system": data[9:11].decode("ascii", "replace"),
        "security_code": _4607_u16(data[11:13]),
        "exercise_indicator": data[13],
        "platform_id": data[14:24].decode("ascii", "replace").strip("\x00").strip(),
        "mission_id": _4607_u32(data[24:28]),
        "job_id": _4607_u32(data[28:32]),
    }


def _4607_decode_mission(data: bytes, pos: int) -> tuple[dict, int]:
    out = {
        "mission_plan": data[pos:pos + 12].decode("ascii", "replace").strip("\x00").strip(),
        "flight_plan": data[pos + 12:pos + 24].decode("ascii", "replace").strip("\x00").strip(),
        "platform_type": data[pos + 24],
        "platform_config": data[pos + 25:pos + 35].decode("ascii", "replace").strip("\x00").strip(),
        "mission_year": _4607_u16(data[pos + 35:pos + 37]),
        "mission_month": data[pos + 37],
        "mission_day": data[pos + 38],
    }
    return out, pos + 39


def _4607_decode_jobdef(data: bytes, pos: int) -> tuple[dict, int]:
    start = pos
    sensor_type = data[pos + 4]
    out = {
        "job_id": _4607_u32(data[pos:pos + 4]),
        "sensor_type": _4607_SENSOR_TYPES.get(sensor_type, sensor_type),
        "sensor_model": data[pos + 5:pos + 11].decode("ascii", "replace").strip("\x00").strip(),
        "target_filtering_flag": data[pos + 11],
        "radar_priority": data[pos + 12],
        "bounding_area_a_lat_deg": round(_4607_sa32(_4607_s32(data[pos + 13:pos + 17])), 7),
        "bounding_area_a_lon_deg": round(_4607_ba32(_4607_u32(data[pos + 17:pos + 21])), 7),
        "bounding_area_b_lat_deg": round(_4607_sa32(_4607_s32(data[pos + 21:pos + 25])), 7),
        "bounding_area_b_lon_deg": round(_4607_ba32(_4607_u32(data[pos + 25:pos + 29])), 7),
        "bounding_area_c_lat_deg": round(_4607_sa32(_4607_s32(data[pos + 29:pos + 33])), 7),
        "bounding_area_c_lon_deg": round(_4607_ba32(_4607_u32(data[pos + 33:pos + 37])), 7),
        "bounding_area_d_lat_deg": round(_4607_sa32(_4607_s32(data[pos + 37:pos + 41])), 7),
        "bounding_area_d_lon_deg": round(_4607_ba32(_4607_u32(data[pos + 41:pos + 45])), 7),
        "radar_mode": _4607_RADAR_MODES.get(data[pos + 45], data[pos + 45]),
        "revisit_interval_s": _4607_u16(data[pos + 46:pos + 48]),
    }
    pos = start + 48
    # Nominal sensor uncertainty / sensing performance fields, all present.
    out["nominal_pos_unc_along_m"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_pos_unc_cross_m"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_pos_unc_alt_m"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_heading_unc_deg"] = data[pos]; pos += 1
    out["nominal_speed_unc_ms"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_sensing_slant_range_unc_m"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_sensing_cross_range_unc_m"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_sensing_vlos_unc_ms"] = _4607_u16(data[pos:pos + 2]); pos += 2
    out["nominal_sensing_mdv_ms"] = data[pos]; pos += 1
    out["nominal_detection_prob_pct"] = data[pos]; pos += 1
    out["nominal_false_alarm_density"] = data[pos]; pos += 1
    out["terrain_elevation_model"] = data[pos]; pos += 1
    out["geoid_model"] = data[pos]; pos += 1
    return out, pos


def _4607_decode_platform_location(data: bytes, pos: int) -> tuple[dict, int]:
    out = {
        "location_time_s": round(_4607_millisec(_4607_u32(data[pos:pos + 4])), 3),
        "platform_lat_deg": round(_4607_sa32(_4607_s32(data[pos + 4:pos + 8])), 7),
        "platform_lon_deg": round(_4607_ba32(_4607_u32(data[pos + 8:pos + 12])), 7),
        "platform_alt_m": round(_4607_centimeters(_4607_s32(data[pos + 12:pos + 16])), 2),
        "platform_track_deg": round(_4607_ba16(_4607_u16(data[pos + 16:pos + 18])), 2),
        "platform_speed_ms": round(_4607_speed_mmps(_4607_u32(data[pos + 18:pos + 22])), 3),
        "platform_vertical_velocity_ms": round(
            _4607_speed_deci(struct.unpack(">b", data[pos + 22:pos + 23])[0]), 1),
    }
    return out, pos + 23


def _4607_decode_target_report(data: bytes, pos: int, mask: int) -> tuple[dict, int]:
    out: dict = {}

    def bit(name: str) -> bool:
        return bool((mask >> _4607_D32[name]) & 1)

    if bit("index"):
        out["target_report_index"] = _4607_u16(data[pos:pos + 2]); pos += 2
    if bit("lat"):
        out["lat_deg"] = round(_4607_sa32(_4607_s32(data[pos:pos + 4])), 7); pos += 4
    if bit("lon"):
        out["lon_deg"] = round(_4607_ba32(_4607_u32(data[pos:pos + 4])), 7); pos += 4
    if bit("delta_lat"):
        # No resolved scale even in the reference dissector — raw signed int.
        out["delta_lat_raw"] = _4607_s16(data[pos:pos + 2]); pos += 2
    if bit("delta_lon"):
        out["delta_lon_raw"] = _4607_s16(data[pos:pos + 2]); pos += 2
    if bit("height"):
        out["height_m"] = _4607_s16(data[pos:pos + 2]); pos += 2
    if bit("radial"):
        out["radial_velocity_ms"] = round(_4607_speed_centi(_4607_s16(data[pos:pos + 2])), 2); pos += 2
    if bit("wrap"):
        out["wrap_velocity_ms"] = round(_4607_speed_centi(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("snr"):
        out["snr_db"] = struct.unpack(">b", data[pos:pos + 1])[0]; pos += 1
    if bit("classification"):
        cls = data[pos]; pos += 1
        out["target_classification"] = _4607_TARGET_CLASSES.get(cls, cls)
        out["target_classification_code"] = cls
    if bit("prob"):
        out["target_class_probability_pct"] = data[pos]; pos += 1
    if bit("unc_slant"):
        out["unc_slant_range_m"] = round(_4607_centimeters(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("unc_cross"):
        out["unc_cross_range_m"] = round(_4607_decimeters(_4607_u16(data[pos:pos + 2])), 1); pos += 2
    if bit("unc_height"):
        out["unc_height_m"] = data[pos]; pos += 1
    if bit("unc_radial"):
        out["unc_radial_velocity_ms"] = round(_4607_speed_centi(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("tag_app"):
        out["truth_tag_application"] = data[pos]; pos += 1
    if bit("tag_entity"):
        out["truth_tag_entity"] = _4607_u32(data[pos:pos + 4]); pos += 4
    if bit("section"):
        out["radar_cross_section_dbsm"] = struct.unpack(">b", data[pos:pos + 1])[0]; pos += 1
    return out, pos


def _4607_decode_dwell(data: bytes, pos: int) -> tuple[dict, list[dict], int]:
    """Returns (dwell context dict, list of target-report dicts, next offset)."""
    mask = _4607_u32(data[pos:pos + 4]) << 32 | _4607_u32(data[pos + 4:pos + 8])
    pos += 8

    def bit(name: str) -> bool:
        return bool((mask >> _4607_D[name]) & 1)

    dwell: dict = {
        "revisit_index": _4607_s16(data[pos:pos + 2]), }
    pos += 2
    dwell["dwell_index"] = _4607_u16(data[pos:pos + 2]); pos += 2
    dwell["last_dwell_of_revisit"] = bool(data[pos]); pos += 1
    target_count = _4607_u16(data[pos:pos + 2]); pos += 2
    dwell["dwell_time_s"] = round(_4607_millisec(_4607_u32(data[pos:pos + 4])), 3); pos += 4
    dwell["sensor_lat_deg"] = round(_4607_sa32(_4607_s32(data[pos:pos + 4])), 7); pos += 4
    dwell["sensor_lon_deg"] = round(_4607_ba32(_4607_u32(data[pos:pos + 4])), 7); pos += 4
    dwell["sensor_alt_m"] = round(_4607_centimeters(_4607_s32(data[pos:pos + 4])), 2); pos += 4

    if bit("scale_lat"):
        dwell["scale_lat_raw"] = _4607_s32(data[pos:pos + 4]); pos += 4
    if bit("scale_lon"):
        dwell["scale_lon_raw"] = _4607_u32(data[pos:pos + 4]); pos += 4
    if bit("unc_along"):
        dwell["sensor_unc_along_m"] = round(_4607_centimeters(_4607_u32(data[pos:pos + 4])), 2); pos += 4
    if bit("unc_cross"):
        dwell["sensor_unc_cross_m"] = round(_4607_centimeters(_4607_u32(data[pos:pos + 4])), 2); pos += 4
    if bit("unc_alt"):
        dwell["sensor_unc_alt_m"] = round(_4607_centimeters(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("track"):
        dwell["sensor_track_deg"] = round(_4607_ba16(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("speed"):
        dwell["sensor_speed_ms"] = round(_4607_speed_mmps(_4607_u32(data[pos:pos + 4])), 3); pos += 4
    if bit("vert_velocity"):
        dwell["sensor_vertical_velocity_ms"] = round(_4607_speed_deci(struct.unpack(">b", data[pos:pos + 1])[0]), 1); pos += 1
    if bit("track_unc"):
        dwell["sensor_track_unc_deg"] = data[pos]; pos += 1
    if bit("speed_unc"):
        dwell["sensor_speed_unc_ms"] = round(_4607_speed_mmps(_4607_u16(data[pos:pos + 2])), 3); pos += 2
    if bit("vv_unc"):
        dwell["sensor_vv_unc_ms"] = round(_4607_speed_centi(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("plat_heading"):
        dwell["platform_heading_deg"] = round(_4607_ba16(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("plat_pitch"):
        dwell["platform_pitch_deg"] = round(_4607_sa16(_4607_s16(data[pos:pos + 2])), 3); pos += 2
    if bit("plat_roll"):
        dwell["platform_roll_deg"] = round(_4607_sa16(_4607_s16(data[pos:pos + 2])), 3); pos += 2

    dwell["dwell_area_center_lat_deg"] = round(_4607_sa32(_4607_s32(data[pos:pos + 4])), 7); pos += 4
    dwell["dwell_area_center_lon_deg"] = round(_4607_ba32(_4607_u32(data[pos:pos + 4])), 7); pos += 4
    dwell["dwell_area_range_half_extent_km"] = round(_4607_kilometers(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    dwell["dwell_area_angle_half_extent_deg"] = round(_4607_ba16(_4607_u16(data[pos:pos + 2])), 2); pos += 2

    if bit("sensor_heading"):
        dwell["sensor_heading_deg"] = round(_4607_ba16(_4607_u16(data[pos:pos + 2])), 2); pos += 2
    if bit("sensor_pitch"):
        dwell["sensor_pitch_deg"] = round(_4607_sa16(_4607_s16(data[pos:pos + 2])), 3); pos += 2
    if bit("sensor_roll"):
        dwell["sensor_roll_deg"] = round(_4607_sa16(_4607_s16(data[pos:pos + 2])), 3); pos += 2
    if bit("mdv"):
        dwell["mdv_ms"] = round(_4607_speed_deci(data[pos]), 1); pos += 1

    targets = []
    for _ in range(target_count):
        report, pos = _4607_decode_target_report(data, pos, mask)
        targets.append(report)
    return dwell, targets, pos


def _4607_text(value, width: int) -> bytes:
    text = str(value if value is not None else "")
    if len(text) > width or not text.isascii():
        raise ValueError("text does not fit {} ASCII characters".format(width))
    return text.ljust(width).encode("ascii")


def _4607_enc_sa32(deg: float) -> bytes:
    return struct.pack(">i", round(deg / 45.0 * (1 << 30)))


def _4607_enc_ba32(deg: float) -> bytes:
    return struct.pack(">I", round((deg % 360.0) / 90.0 * (1 << 30)) & 0xFFFFFFFF)


def _4607_encode_packet(header: dict, dwell: dict, targets: list[dict]) -> bytes | None:
    """One STANAG 4607 packet: the 32-byte header and one Dwell segment with its target reports, the reverse of `_4607_decode_packet` for those parts.
    The dwell takes the keys `_4607_decode_dwell` produces (mandatory: revisit_index, dwell_index, dwell_time_s, sensor_lat/lon/alt, dwell area centre and
    extents; the optional existence-mask items are not written). A target report field is written when every target has it: target_report_index, lat_deg,
    lon_deg, height_m, radial_velocity_ms, snr_db, target_classification_code, target_class_probability_pct, radar_cross_section_dbsm. None when a value does
    not fit (a text too long, a number out of range)."""
    try:
        mask = 0
        fields = (("index", "target_report_index"), ("lat", "lat_deg"), ("lon", "lon_deg"), ("height", "height_m"), ("radial", "radial_velocity_ms"),
                  ("snr", "snr_db"), ("classification", "target_classification_code"), ("prob", "target_class_probability_pct"), ("section", "radar_cross_section_dbsm"))
        used = [(bit, key) for bit, key in fields if targets and all(t.get(key) is not None for t in targets)]
        for bit, _ in used:
            mask |= 1 << _4607_D32[bit]
        body = bytearray(mask.to_bytes(8, "big"))
        body += struct.pack(">hHBH", int(dwell.get("revisit_index", 0)), int(dwell["dwell_index"]), 1 if dwell.get("last_dwell_of_revisit") else 0, len(targets))
        body += struct.pack(">I", round(float(dwell["dwell_time_s"]) * 1000))
        body += _4607_enc_sa32(float(dwell["sensor_lat_deg"])) + _4607_enc_ba32(float(dwell["sensor_lon_deg"]))
        body += struct.pack(">i", round(float(dwell["sensor_alt_m"]) * 100))
        body += _4607_enc_sa32(float(dwell["dwell_area_center_lat_deg"])) + _4607_enc_ba32(float(dwell["dwell_area_center_lon_deg"]))
        body += struct.pack(">HH", round(float(dwell["dwell_area_range_half_extent_km"]) * 128), round(float(dwell["dwell_area_angle_half_extent_deg"]) / 90.0 * (1 << 14)))
        for target in targets:
            for bit, key in used:
                value = target[key]
                if bit == "index":
                    body += struct.pack(">H", int(value))
                elif bit == "lat":
                    body += _4607_enc_sa32(float(value))
                elif bit == "lon":
                    body += _4607_enc_ba32(float(value))
                elif bit == "height":
                    body += struct.pack(">h", int(round(float(value))))
                elif bit == "radial":
                    body += struct.pack(">h", round(float(value) * 100))
                elif bit in ("snr", "section"):
                    body += struct.pack(">b", int(value))
                else:                                            # classification code, probability
                    body += struct.pack(">B", int(value))
        segment = bytes([_4607_DWELL_SEGMENT]) + struct.pack(">I", len(body) + 5) + bytes(body)
        head = (_4607_text(header.get("edition", "3"), 1) + _4607_text(header.get("version", "0"), 1) + struct.pack(">I", 32 + len(segment))
                + _4607_text(header.get("nationality", ""), 2) + bytes([int(header.get("security_classification", 0))]) + _4607_text(header.get("security_system", ""), 2)
                + struct.pack(">H", int(header.get("security_code", 0))) + bytes([int(header.get("exercise_indicator", 0))]) + _4607_text(header.get("platform_id", ""), 10)
                + struct.pack(">II", int(header.get("mission_id", 0)), int(header.get("job_id", 0))))
    except (KeyError, ValueError, TypeError, OverflowError, struct.error):
        return None
    return head + segment


def _4607_decode_packet(data: bytes) -> tuple[dict, list[dict]] | None:
    """Returns (packet header dict, list of NormalizedTrack-shaped dicts) or
    None if the buffer is too short to even hold a header."""
    header = _4607_decode_header(data)
    if header is None:
        return None
    tracks: list[dict] = []
    pos = 32
    size = min(header["packet_size"], len(data))
    while pos + 5 <= size:
        seg_type = data[pos]
        seg_size = _4607_u32(data[pos + 1:pos + 5])
        if seg_size < 5:
            break
        seg_end = pos + seg_size
        body = pos + 5
        if seg_type == _4607_MISSION_SEGMENT:
            _mission, _ = _4607_decode_mission(data, body)
        elif seg_type == _4607_JOB_DEFINITION_SEGMENT:
            _jobdef, _ = _4607_decode_jobdef(data, body)
        elif seg_type == _4607_PLATFORM_LOCATION_SEGMENT:
            _ploc, _ = _4607_decode_platform_location(data, body)
        elif seg_type == _4607_DWELL_SEGMENT:
            dwell, targets, _ = _4607_decode_dwell(data, body)
            for report in targets:
                track = {
                    "_ts": time.time(),
                    "_src": "STANAG 4607",
                    # target_report_index is only unique WITHIN one dwell
                    # (it resets each dwell — the base 4607 dwell segment
                    # has no persistent per-target track ID at all, unlike
                    # STANAG 4586's or a radar decoder's own stable IDs).
                    # Without dwell_index in the key, two unrelated targets
                    # in two different dwells that land on the same index
                    # collide onto one uid — a map marker jumping between
                    # them, same failure class as the aartos antenna-site
                    # uid-churn bug. This does NOT correlate the same
                    # physical target across dwells (4607 alone can't); it
                    # only guarantees two different reports never share a
                    # uid, which is the part that was actually broken.
                    "uid": "stanag4607-{}-{}-{}".format(
                        header["job_id"], dwell["dwell_index"],
                        report.get("target_report_index", len(tracks))),
                    "job_id": header["job_id"],
                    "dwell_index": dwell["dwell_index"],
                    "dwell_time_s": dwell["dwell_time_s"],
                    "sensor_lat_deg": dwell["sensor_lat_deg"],
                    "sensor_lon_deg": dwell["sensor_lon_deg"],
                    "sensor_alt_m": dwell["sensor_alt_m"],
                }
                track.update(report)
                tracks.append(track)
        pos = seg_end
    return header, tracks


class _4607_Decoder:
    encode = staticmethod(_4607_encode_packet)

    def __init__(self, options: dict) -> None:
        pass

    def decode(self, data: bytes, origin: str) -> list:
        """One GMTI packet -> its target reports that carry an absolute position."""
        try:
            result = _4607_decode_packet(data)
        except (struct.error, IndexError, ValueError):
            return []
        if result is None:
            return []
        return [(track, {}) for track in result[1] if "lat_deg" in track and "lon_deg" in track]


# ============================================================================
# STANAG 4609 — MISB KLV video metadata
#
# Subscribes to the raw MISB KLV packets that bridges/vendors/milspec/4609_bridge.py ingests
# from the SRT/MPEG-TS transport, decodes a small, safe subset of common MISB
# ST 0601 fields, and publishes positioned frames as canonical tracks
# (SAPIENT / JSON / protobuf views). SRT/ffmpeg ingest is the bridge's job;
# this protocol never touches the transport and never transcodes the video
# essence itself.
#
# The decoder is intentionally conservative:
# - a positioned frame (sensor or frame-centre lat/lon present) becomes a
#   track; its exact KLV bytes ride the /raw sibling of the object key
# - non-positioned KLV carries no canonical track: its bytes already live on
#   the fabric via the ingress bridge, so the decoder stays silent
#
# Config is the route's (stanag_4609.route.json): STANAG4609_SOURCE, the stream name when the raw key carries none.
# ============================================================================

import base64
from datetime import datetime, timezone

_4609_SOURCE     = "stanag_4609"
_4609_READ_CHUNK  = 65536
_4609_MAX_KLV_BYTES = 1048576

_4609_KLV_PREFIX = b"\x06\x0E\x2B\x34"
_4609_ST0601_LOCAL_SET_KEY = bytes.fromhex("060e2b34020b01010e01030101000000")


def _4609_decode_ber(data: bytes) -> tuple[int, int]:
    if not data:
        raise ValueError("missing BER length")
    first = data[0]
    if first < 0x80:
        return first, 1
    count = first & 0x7F
    if count == 0:
        raise ValueError("indefinite BER lengths are not supported")
    if count > 8:
        raise ValueError("BER length exceeds 64 bits")
    if len(data) < 1 + count:
        raise ValueError("short BER length")
    return int.from_bytes(data[1:1 + count], "big"), 1 + count


def _4609_decode_unsigned(raw: bytes, minimum: float, maximum: float) -> float:
    value = int.from_bytes(raw, "big", signed=False)
    scale = (1 << (8 * len(raw))) - 1
    return minimum + (value / scale) * (maximum - minimum) if scale else minimum


def _4609_decode_signed(raw: bytes, minimum: float, maximum: float) -> float:
    value = int.from_bytes(raw, "big", signed=True)
    min_raw = -(1 << (8 * len(raw) - 1))
    max_raw = (1 << (8 * len(raw) - 1)) - 1
    if value == min_raw:
        raise ValueError("MISB reserved signed integer error value")
    return minimum + ((value + max_raw) / (2 * max_raw)) * (maximum - minimum)


def _4609_looks_like_klv_key(key: bytes) -> bool:
    return len(key) == 16 and key.startswith(_4609_KLV_PREFIX)


def _4609_encode_ber(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative BER length")
    if value < 0x80:
        return bytes((value,))
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return bytes((0x80 | len(raw),)) + raw


def _4609_encode_unsigned(value: float, minimum: float, maximum: float, size: int) -> bytes:
    """The reverse of _4609_decode_unsigned: a value in [minimum, maximum] as `size` bytes (MISB linear mapping)."""
    if not minimum <= value <= maximum:
        raise ValueError("value outside the range of the MISB item")
    scale = (1 << (8 * size)) - 1
    return round((value - minimum) / (maximum - minimum) * scale).to_bytes(size, "big")


def _4609_encode_signed(value: float, minimum: float, maximum: float, size: int) -> bytes:
    """The reverse of _4609_decode_signed: the most-negative code word is MISB's error indicator and is never produced."""
    if not minimum <= value <= maximum:
        raise ValueError("value outside the range of the MISB item")
    max_raw = (1 << (8 * size - 1)) - 1
    return (round((value - minimum) / (maximum - minimum) * 2 * max_raw) - max_raw).to_bytes(size, "big", signed=True)


def _4609_st0601_checksum(packet_without_checksum_value: bytes) -> int:
    """The ST 0601 running 16-bit checksum over the key, length and local set up to and including the checksum item's tag and length."""
    total = 0
    for index, byte in enumerate(packet_without_checksum_value):
        total = (total + (byte << (8 * ((index + 1) % 2)))) & 0xFFFF
    return total


_4609_ST0601_FIELDS = (            # (tag, decoded key, kind, minimum, maximum)
    (2, "timestamp_us", "u64", 0, 0),
    (5, "platform_heading_deg", "u16", 0.0, 360.0),
    (13, "sensor_lat_deg", "s32", -90.0, 90.0),
    (14, "sensor_lon_deg", "s32", -180.0, 180.0),
    (15, "sensor_alt_m", "u16", -900.0, 19_000.0),
    (18, "sensor_relative_azimuth_deg", "u32", 0.0, 360.0),
    (19, "sensor_relative_elevation_deg", "s32", -180.0, 180.0),
    (23, "frame_center_lat_deg", "s32", -90.0, 90.0),
    (24, "frame_center_lon_deg", "s32", -180.0, 180.0),
    (25, "frame_center_alt_m", "u16", -900.0, 19_000.0),
)


def _4609_encode_st0601(fields: dict) -> bytes | None:
    """One complete ST 0601 KLV packet (universal key, BER length, local set, checksum) from the keys `_4609_decode_st0601` produces; the reverse of
    parse + decode. Tags it does not know come back from `raw_tags_hex`. None when a value is outside its MISB range or a raw tag is not hex."""
    local = bytearray()
    try:
        for tag, key, kind, minimum, maximum in _4609_ST0601_FIELDS:
            value = fields.get(key)
            if value is None:
                continue
            raw = (int(value).to_bytes(8, "big") if kind == "u64" else _4609_encode_unsigned(float(value), minimum, maximum, int(kind[1:]) // 8) if kind[0] == "u"
                   else _4609_encode_signed(float(value), minimum, maximum, int(kind[1:]) // 8))
            local += bytes([tag]) + _4609_encode_ber(len(raw)) + raw
        for tag, hexed in sorted((fields.get("raw_tags_hex") or {}).items(), key=lambda item: int(item[0])):
            if int(tag) in (1,) or int(tag) >= 128:
                continue                                         # the checksum is recomputed; multi-byte tags are not written
            raw = bytes.fromhex(hexed)
            local += bytes([int(tag)]) + _4609_encode_ber(len(raw)) + raw
    except (ValueError, TypeError, OverflowError):
        return None
    if not local:
        return None
    body_len = len(local) + 4                                    # the checksum item: tag 1, length 2, two value bytes
    head = _4609_ST0601_LOCAL_SET_KEY + _4609_encode_ber(body_len) + bytes(local) + b"\x01\x02"
    return head + _4609_st0601_checksum(head).to_bytes(2, "big")


def _4609_decode_ber_oid(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for _ in range(10):
        if pos >= len(data):
            raise ValueError("truncated BER-OID tag")
        byte = data[pos]; pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos
    raise ValueError("BER-OID tag exceeds 64 bits")


def _4609_parse_local_set(value: bytes) -> dict[int, bytes]:
    tags: dict[int, bytes] = {}
    pos = 0
    while pos < len(value):
        tag, pos = _4609_decode_ber_oid(value, pos)
        tag_len, len_size = _4609_decode_ber(value[pos:])
        pos += len_size
        if pos + tag_len > len(value):
            raise ValueError("truncated MISB local-set value")
        tags[tag] = value[pos:pos + tag_len]
        pos += tag_len
    return tags


def _4609_decode_st0601(tags: dict[int, bytes]) -> dict[str, object]:
    out: dict[str, object] = {}

    def mapped_signed(raw: bytes | None, size: int, minimum: float, maximum: float):
        if raw is None or len(raw) != size:
            return None
        try:
            return _4609_decode_signed(raw, minimum, maximum)
        except ValueError:
            # The most-negative code word is MISB's reserved error indicator,
            # not the minimum coordinate/angle. Omit that field but retain the
            # rest of the Local Set and its exact raw KLV bytes.
            return None

    timestamp = tags.get(2)
    if timestamp and len(timestamp) == 8:
        timestamp_us = int.from_bytes(timestamp, "big", signed=False)
        out["timestamp_us"] = timestamp_us
        try:
            out["timestamp_iso"] = datetime.fromtimestamp(timestamp_us / 1_000_000, tz=timezone.utc).isoformat()
        except (OverflowError, ValueError):
            pass

    heading = tags.get(5)
    if heading and len(heading) == 2:
        out["platform_heading_deg"] = round(_4609_decode_unsigned(heading, 0.0, 360.0), 3)

    altitude = tags.get(15)
    if altitude and len(altitude) == 2:
        out["sensor_alt_m"] = round(_4609_decode_unsigned(altitude, -900.0, 19_000.0), 2)

    lat = tags.get(13)
    lat_value = mapped_signed(lat, 4, -90.0, 90.0)
    if lat_value is not None:
        out["sensor_lat_deg"] = round(lat_value, 6)

    lon = tags.get(14)
    lon_value = mapped_signed(lon, 4, -180.0, 180.0)
    if lon_value is not None:
        out["sensor_lon_deg"] = round(lon_value, 6)

    rel_az = tags.get(18)
    if rel_az and len(rel_az) == 4:
        out["sensor_relative_azimuth_deg"] = round(_4609_decode_unsigned(rel_az, 0.0, 360.0), 3)

    rel_el = tags.get(19)
    rel_el_value = mapped_signed(rel_el, 4, -180.0, 180.0)
    if rel_el_value is not None:
        out["sensor_relative_elevation_deg"] = round(rel_el_value, 3)

    frame_lat = tags.get(23)
    frame_lat_value = mapped_signed(frame_lat, 4, -90.0, 90.0)
    if frame_lat_value is not None:
        out["frame_center_lat_deg"] = round(frame_lat_value, 6)

    frame_lon = tags.get(24)
    frame_lon_value = mapped_signed(frame_lon, 4, -180.0, 180.0)
    if frame_lon_value is not None:
        out["frame_center_lon_deg"] = round(frame_lon_value, 6)

    frame_altitude = tags.get(25)
    if frame_altitude and len(frame_altitude) == 2:
        out["frame_center_alt_m"] = round(_4609_decode_unsigned(frame_altitude, -900.0, 19_000.0), 2)

    raw_tags: dict[str, str] = {}
    for tag, raw in tags.items():
        if tag in {2, 5, 13, 14, 15, 18, 19, 23, 24, 25}:
            continue
        raw_tags[str(tag)] = raw.hex()
    if raw_tags:
        out["raw_tags_hex"] = raw_tags

    return out


def _4609_parse_klv_packets(stream):
    buf = bytearray()
    while True:
        chunk = stream.read(_4609_READ_CHUNK)
        if not chunk:
            return
        buf.extend(chunk)
        while True:
            if len(buf) < 17:
                break
            if not _4609_looks_like_klv_key(bytes(buf[:16])):
                idx = bytes(buf).find(_4609_KLV_PREFIX, 1)
                if idx < 0:
                    # Preserve a possible prefix split across read() chunks.
                    keep = min(len(buf), len(_4609_KLV_PREFIX) - 1)
                    if len(buf) > keep:
                        del buf[:-keep]
                    break
                del buf[:idx]
                continue
            first_length = buf[16]
            if first_length & 0x80:
                length_octets = first_length & 0x7F
                if length_octets == 0 or length_octets > 8:
                    del buf[0]
                    continue
                if len(buf) < 17 + length_octets:
                    break
            try:
                value_len, len_size = _4609_decode_ber(bytes(buf[16:]))
            except ValueError:
                if buf:
                    del buf[0]
                break
            if value_len > _4609_MAX_KLV_BYTES:
                del buf[0]
                continue
            total_len = 16 + len_size + value_len
            if len(buf) < total_len:
                break
            key = bytes(buf[:16])
            value = bytes(buf[16 + len_size:total_len])
            del buf[:total_len]
            yield key, value


def _4609_split_klv_packet(packet: bytes) -> tuple[bytes, bytes] | None:
    if len(packet) < 17:
        return None
    key = packet[:16]
    if not _4609_looks_like_klv_key(key):
        return None
    value_len, len_size = _4609_decode_ber(packet[16:])
    if value_len > _4609_MAX_KLV_BYTES:
        return None
    total_len = 16 + len_size + value_len
    if len(packet) != total_len:
        return None
    return key, packet[16 + len_size:total_len]


def _4609_track(packet_index: int, key: bytes, value: bytes, stream_id: str, source: str) -> dict | None:
    """One raw KLV packet -> a track, only if it carries a position.

    Non-positioned KLV produces no canonical output: its exact bytes already
    live on the fabric (the ingress bridge put them there).
    """
    raw_packet = key + _4609_encode_ber(len(value)) + value
    payload = {
        "_ts": time.time(),
        "_src": source,
        "stream_id": stream_id,
        "source_tag": source,
        "packet_index": packet_index,
        "klv_key": key.hex(),
        "klv_len": len(value),
        "klv_raw_b64": base64.b64encode(raw_packet).decode("ascii"),
    }

    if _4609_looks_like_klv_key(key) and key == _4609_ST0601_LOCAL_SET_KEY:
        tags = _4609_parse_local_set(value)
        decoded = _4609_decode_st0601(tags)
        payload.update(decoded)

        lat = decoded.get("sensor_lat_deg")
        lon = decoded.get("sensor_lon_deg")
        if lat is None: lat = decoded.get("frame_center_lat_deg")
        if lon is None: lon = decoded.get("frame_center_lon_deg")
        if lat is not None and lon is not None:
            payload["lat_deg"] = lat
            payload["lon_deg"] = lon
        if "platform_heading_deg" in decoded:
            payload["heading_deg"] = decoded["platform_heading_deg"]
        altitude = decoded.get("sensor_alt_m")
        if altitude is None: altitude = decoded.get("frame_center_alt_m")
        if altitude is not None: payload["geo_alt_m"] = altitude

    if "lat_deg" not in payload or "lon_deg" not in payload:
        return None
    # The stream is the object: its identity is the ingress source tag, so
    # successive frames update one contact instead of spawning a new key each frame.
    payload["uid"] = stream_id
    return payload


class _4609_Decoder:
    """One KLV feed. A positioned frame is a track on the object key in every view; the route also puts the exact packet on its raw sibling."""

    encode = staticmethod(_4609_encode_st0601)

    def __init__(self, options: dict) -> None:
        self.source = (options.get("source") or _4609_SOURCE).strip() or _4609_SOURCE
        self.index = 0

    def decode(self, data: bytes, origin: str) -> list:
        parsed = _4609_split_klv_packet(data)
        if parsed is None:
            return []
        # Contact identity is the ingress source segment of the raw key; the configured source when the key carries none.
        source = origin if origin and "/" not in origin and "*" not in origin else self.source
        track = _4609_track(self.index, parsed[0], parsed[1], source, source)
        self.index += 1
        return [(track, {"event": "track"})] if track else []


# Backward-compatible bare aliases (test_protocol_conformance.py conformance surface).
ST0601_LOCAL_SET_KEY = _4609_ST0601_LOCAL_SET_KEY
parse_local_set = _4609_parse_local_set
decode_st0601 = _4609_decode_st0601
decode_signed = _4609_decode_signed
split_klv_packet = _4609_split_klv_packet
parse_klv_packets = _4609_parse_klv_packets
_encode_ber = _4609_encode_ber


# ============================================================================
# STANAG 5516 — Link 16 / JREAP-C
#
# Receives Link 16 J-series messages encapsulated in JREAP-C UDP packets
# (MIL-STD-3011 / STANAG 5602) and publishes decoded tactical tracks to the
# EFDI Zenoh fabric so tak_layer.py can forward them to ATAK.
#
# Protocol stack:
#     UDP (port 3010)
#       |-- JREAP-C header (4 bytes)
#             |-- J-series words (75 bits each, LSB-padded to 10 bytes)
#                   |-- Message label -> J3.2 / J2.2 / J3.5 / J3.7 ...
#
# Message types decoded:
#     J2.2  PPLI Air        — friendly air unit (own-force position report)
#     J2.5  PPLI Surface    — friendly surface unit
#     J3.2  Air Track       — surveillance air track (cooperative / PSR)
#     J3.5  Surface Track   — surface track
#     J3.7  Land Track      — land track
#
# Position encoding (Binary Angular Measurement — BAM):
#     All positions in Link 16 use signed integer BAM fractions of the full
#     circle. The conversion is: degrees = raw x (360 / 2^bits)
#     (Some fields use 25-bit lat / 26-bit lon within the 75-bit word.)
#
# NOTE: Bit field positions in this file are based on MIL-STD-6016F /
# STANAG 5516 (Edition 5) unclassified summary tables. If your terminal uses
# an earlier edition (MIL-STD-6016C/D/E) verify the field offsets before
# operational use — minor revisions moved some sub-fields.
#
# Output keys (stanag_5516.route.json: <root>/<domain>/stanag_5516/c2/<tail>, tail from the table below):
#     air   friendly|hostile|neutral /aircraft, unknown        — J2.2 / J3.2
#     sea   friendly|hostile|neutral|unknown /vessel           — J2.5 / J3.5
#     land  friendly|hostile|neutral|unknown /unit             — J3.7
#
# Configuration is the route's: STANAG5516_PORT (JREAP-C UDP listen port, default 3010). TCP is not offered:
# there is no verified JREAP-C stream framing/length ICD.
# ============================================================================

_5516_WORD_BITS  = 75
_5516_WORD_BYTES = 10     # 75 bits padded to 80 bits (5 unused LSBs per word)

# J-series message labels (J-number x 8 + sub-label encoding)
# Label field: bits 2-7 = J-number (0-63), bits 8-11 = sub-label (0-15)
_5516_LABEL = {
    (2, 2): "J2.2",   # PPLI Air
    (2, 5): "J2.5",   # PPLI Surface
    (3, 2): "J3.2",   # Air Track
    (3, 5): "J3.5",   # Surface Track
    (3, 7): "J3.7",   # Land Track
}

# Force/identity codes -> affiliation slug
_5516_ID_AFF = {
    0b000: "friendly",   # Friend
    0b001: "neutral",    # Neutral
    0b010: "hostile",    # Hostile/Suspect
    0b011: "unknown",    # Unknown
    0b100: "hostile",    # Suspect (treat as hostile)
    0b101: "friendly",   # Assumed Friend
}

# Key tail per (domain, affiliation): "air unknown" has no entity segment, as it always had
_5516_TAIL = {
    ("air",  "friendly"): "friendly/aircraft", ("air",  "hostile"): "hostile/aircraft",
    ("air",  "neutral"):  "neutral/aircraft",  ("air",  "unknown"): "unknown",
    ("sea",  "friendly"): "friendly/vessel",   ("sea",  "hostile"): "hostile/vessel",
    ("sea",  "neutral"):  "neutral/vessel",    ("sea",  "unknown"): "unknown/vessel",
    ("land", "friendly"): "friendly/unit",     ("land", "hostile"): "hostile/unit",
    ("land", "neutral"):  "neutral/unit",      ("land", "unknown"): "unknown/unit",
}


class _5516_BitReader:
    """Extract arbitrary-width fields from a 75-bit Link 16 word.

    Words are transmitted MSB-first, padded to 80 bits (10 bytes) with 5
    unused LSBs. Field offsets are 0-based from the MSB of the 75-bit word.
    """

    def __init__(self, data: bytes):
        # Use only the first 75 bits (top bits of the 10-byte block)
        self._val = int.from_bytes(data[:10], "big") >> 5   # shift off 5 padding bits
        self._bits = 75

    def u(self, offset: int, width: int) -> int:
        """Unsigned field: offset bits from MSB, width bits wide."""
        shift = self._bits - offset - width
        if shift < 0:
            return 0
        return (self._val >> shift) & ((1 << width) - 1)

    def s(self, offset: int, width: int) -> int:
        """Signed (two's complement) field."""
        v = self.u(offset, width)
        if v >= (1 << (width - 1)):
            v -= (1 << width)
        return v

    def bam(self, offset: int, width: int) -> float:
        """Signed BAM field -> decimal degrees. Full circle = 2^width LSBs."""
        return self.s(offset, width) * (360.0 / (1 << width))


def _5516_parse_jreap_header(data: bytes) -> tuple[int, int, bytes]:
    """Parse 4-byte JREAP-C PDU header. Returns (pdu_type, seq_num, payload)."""
    if len(data) < 4:
        raise ValueError("Packet too short for JREAP-C header")
    version  = data[0]
    if version != 0x01:
        raise ValueError("Unsupported JREAP-C version: {}".format(version))
    pdu_type = data[1]   # 0x00=init 0x01=J-series 0x02=keepalive 0x03=term
    seq_num  = struct.unpack(">H", data[2:4])[0]
    return pdu_type, seq_num, data[4:]


def _5516_extract_words(payload: bytes) -> list[bytes]:
    """Split JREAP-C payload into individual 75-bit words (each padded to 10 bytes)."""
    words = []
    off = 0
    while off + _5516_WORD_BYTES <= len(payload):
        words.append(payload[off:off + _5516_WORD_BYTES])
        off += _5516_WORD_BYTES
    return words


def _5516_word_label(w: "_5516_BitReader") -> tuple[int, int]:
    """Extract (J-number, sub-label) from the label field of a word header.

    Per MIL-STD-6016F, the label occupies bits 2-7 (J-number, 6 bits) and
    bits 8-11 (sub-label, 4 bits) of the initial word.
    """
    jnum  = w.u(2, 6)    # bits 2-7
    sub   = w.u(8, 4)    # bits 8-11
    return jnum, sub


# Bit positions below follow MIL-STD-6016F Table A-E-III (Air Track J3.2)
# and Table A-E-I (PPLI J2.2). Unclassified field positions only.
#
# Initial word (word 0): bits 0-74
# Continuation word 1:   bits 75-149
# Continuation word 2:   bits 150-224
#
# For 3-word messages, concatenate the three 75-bit words into a 225-bit
# stream, then read fields by absolute bit offset.

class _5516_MultiWordReader:
    """Read bit fields across multiple 75-bit words (concatenated)."""

    def __init__(self, words: list[bytes]):
        bits = b""
        for w in words:
            # Each 10-byte block: top 75 bits are data, bottom 5 are padding
            val = int.from_bytes(w[:10], "big") >> 5
            bits += val.to_bytes(10, "big")
        # total available bits = len(words) x 75 (stored in top bits of each 10B)
        self._total_bytes = len(words) * 10
        self._val  = int.from_bytes(bits, "big")
        self._bits = len(words) * 80  # stored width (includes per-word padding bytes)
        self._word_count = len(words)

    def _effective_offset(self, bit: int) -> int:
        """Map logical bit offset (across 75-bit words) to storage bit offset."""
        word_idx  = bit // 75
        bit_in_w  = bit % 75
        # After >>5 each block has 5 leading zeros then 75 data bits — skip them
        return word_idx * 80 + bit_in_w + 5

    def u(self, bit: int, width: int) -> int:
        """Unsigned field at logical bit offset across concatenated 75-bit words."""
        eff = self._effective_offset(bit)
        shift = self._bits - eff - width
        if shift < 0 or width <= 0:
            return 0
        return (self._val >> shift) & ((1 << width) - 1)

    def s(self, bit: int, width: int) -> int:
        v = self.u(bit, width)
        if v >= (1 << (width - 1)):
            v -= (1 << width)
        return v

    def bam(self, bit: int, width: int) -> float:
        return self.s(bit, width) * (360.0 / (1 << width))


# J3.2  Air Track  (3 words, 225 bits)
# Ref: MIL-STD-6016F, Table A-E-III / STANAG 5516 Ed.5, Annex E
#
# Word 0 (bits 0-74):
#   0- 1  Word type = 00 (initial)
#   2- 7  Label = 000011 (J-number 3)
#   8-11  Sub-label = 0010 (J3.2)
#  12-13  Link name (network)
#  14-16  Track quality (1-7)
#  17-19  Identity/force: 000=friend 001=neutral 010=hostile 011=unknown
#  20-21  Exercise (00=live 01=exercise 10=sim)
#  22-23  Track number MSBs (2 bits)
#  24-34  Track number (10 bits)  [total 12-bit track number]
#  35-59  Latitude (25-bit signed BAM -> x180/2^24 deg)
#  60-74  Longitude MSBs (15 bits)
#
# Word 1 (bits 75-149):
#  75-85  Longitude LSBs (11 bits, combined with above = 26-bit signed BAM)
#  86-96  Altitude (11-bit, 100 ft per LSB, offset -1000 ft -> alt = raw*100 - 100000)
#  97-108 Speed (12-bit unsigned, 1 kt per LSB)
# 109-119 Heading (11-bit unsigned BAM -> x360/2048)
# 120-149 (additional fields, environment type, etc.)

def _5516_decode_j32(words: list[bytes]) -> dict | None:
    """Decode J3.2 Air Track from a list of 3 word buffers."""
    if len(words) < 3:
        return None
    r = _5516_MultiWordReader(words)

    identity_raw = r.u(17, 3)
    aff          = _5516_ID_AFF.get(identity_raw, "unknown")

    track_num    = (r.u(22, 2) << 10) | r.u(24, 10)   # 12-bit track number

    lat_raw      = r.s(35, 25)
    lat_deg      = lat_raw * (180.0 / (1 << 24))

    lon_msb      = r.u(60, 15)
    lon_lsb      = r.u(75, 11)
    lon_raw_u    = (lon_msb << 11) | lon_lsb           # 26-bit unsigned
    lon_raw_s    = lon_raw_u - (1 << 26) if lon_raw_u >= (1 << 25) else lon_raw_u
    lon_deg      = lon_raw_s * (360.0 / (1 << 26))

    alt_raw      = r.u(86, 11)
    alt_ft       = alt_raw * 100 - 100_000             # offset encoding

    spd_raw      = r.u(97, 12)
    spd_ms       = spd_raw * 0.514444                  # kt -> m/s

    hdg_raw      = r.u(109, 11)
    hdg_deg      = hdg_raw * (360.0 / 2048.0)

    if abs(lat_deg) > 90 or abs(lon_deg) > 180:
        return None

    return {
        "_ts":         time.time(),
        "_src":        "Link 16 J3.2",
        "track_num":   track_num,
        "affiliation": aff,
        "lat_deg":     round(lat_deg, 6),
        "lon_deg":     round(lon_deg, 6),
        "alt_baro_ft": round(alt_ft),
        "speed_ms":    round(spd_ms, 1),
        "heading_deg": round(hdg_deg, 1),
    }


# J2.2  PPLI Air  (3 words, 225 bits)
# Ref: MIL-STD-6016F, Table A-E-I
# PPLI = Precise Participant Location and Identification (self-report)
# Always friendly — emitting own-force units identify themselves.
#
# Word 0:
#   0- 1  Word type = 00
#   2- 7  Label = 000010 (J-number 2)
#   8-11  Sub-label = 0010 (J2.2)
#  12-23  Source Track Number (STN, 12-bit own-force ID)
#  24-48  Latitude (25-bit signed BAM)
#  49-74  Longitude (26-bit signed BAM)
#
# Word 1:
#  75-85  First continuation-word field
#  86-95  Altitude (10-bit, 100 ft/LSB, offset)
#  96-107 Speed (12-bit unsigned, 1 kt/LSB)
# 108-118 Heading (11-bit unsigned BAM)
# 119-131 STN callsign extension / activity fields

def _5516_decode_j22(words: list[bytes]) -> dict | None:
    """Decode J2.2 PPLI Air from a list of 3 word buffers."""
    if len(words) < 3:
        return None
    r = _5516_MultiWordReader(words)

    stn          = r.u(12, 12)                         # source track number (unit ID)

    lat_raw      = r.s(24, 25)
    lat_deg      = lat_raw * (180.0 / (1 << 24))

    lon_msb      = r.u(49, 26)
    lon_raw_u    = lon_msb                             # complete 26-bit BAM field
    lon_raw_s    = lon_raw_u - (1 << 26) if lon_raw_u >= (1 << 25) else lon_raw_u     # 26-bit two's complement (was 1 << 25: a western PPLI came out 180 degrees off)
    lon_deg      = lon_raw_s * (360.0 / (1 << 26))

    alt_raw      = r.u(86, 10)
    alt_ft       = alt_raw * 100 - 100_000

    spd_raw      = r.u(96, 12)
    spd_ms       = spd_raw * 0.514444

    hdg_raw      = r.u(108, 11)
    hdg_deg      = hdg_raw * (360.0 / 2048.0)

    if abs(lat_deg) > 90 or abs(lon_deg) > 180:
        return None

    return {
        "_ts":         time.time(),
        "_src":        "Link 16 J2.2",
        "track_num":   stn,
        "affiliation": "friendly",   # PPLI = always own-force friendly
        "lat_deg":     round(lat_deg, 6),
        "lon_deg":     round(lon_deg, 6),
        "alt_baro_ft": round(alt_ft),
        "speed_ms":    round(spd_ms, 1),
        "heading_deg": round(hdg_deg, 1),
    }


# J3.5  Surface Track  (same layout as J3.2 except altitude = MSL, no speed)
# J3.7  Land Track     (same layout, altitude = terrain clearance)
# Both are 3-word messages with identical position encoding as J3.2.

def _5516_decode_j35(words: list[bytes]) -> dict | None:
    """Decode J3.5 Surface Track (same layout as J3.2, sea domain)."""
    track = _5516_decode_j32(words)
    if track:
        track["_src"] = "Link 16 J3.5"
        track["domain"] = "sea"
    return track


def _5516_decode_j25(words: list[bytes]) -> dict | None:
    """Decode J2.5 PPLI Surface (same layout as J2.2, sea domain)."""
    track = _5516_decode_j22(words)
    if track:
        track["_src"] = "Link 16 J2.5"
        track["domain"] = "sea"
    return track


def _5516_decode_j37(words: list[bytes]) -> dict | None:
    """Decode J3.7 Land Track."""
    track = _5516_decode_j32(words)
    if track:
        track["_src"] = "Link 16 J3.7"
        track["domain"] = "land"
    return track


# ---- Link 16 J-series ENCODER (the reverse of the decoders above, with the same field layout) ---------------------------------------------------
# The layout is the decoder's (positions marked unclassified/approximate there): an encoder from the same table, checked by round trip through the decoders
# (tests/test_stanag5516_encode.py). It is exactly as right as that layout is; check both against MIL-STD-6016 before exchanging real J-messages.

class _5516_BitWriter:
    """Set fields by absolute bit offset in a message of whole 75-bit words (MSB first), the writing twin of _5516_MultiWordReader."""

    def __init__(self, words: int):
        self._words = words
        self._val = 0

    def put(self, bit: int, width: int, value: int) -> None:
        if value < 0:
            value += 1 << width
        if not 0 <= value < (1 << width):
            raise ValueError("value does not fit {} bits".format(width))
        shift = self._words * 75 - bit - width
        if shift < 0:
            raise ValueError("field past the end of the message")
        self._val |= value << shift

    def words(self) -> list[bytes]:
        out = []
        for index in range(self._words):
            chunk = (self._val >> ((self._words - 1 - index) * 75)) & ((1 << 75) - 1)
            out.append((chunk << 5).to_bytes(10, "big"))
        return out


_5516_AFF_CODE = {"friendly": 0b000, "neutral": 0b001, "hostile": 0b010, "unknown": 0b011}


def _5516_encode_words(msg_type: str, track: dict) -> list[bytes] | None:
    """The three 75-bit words of a J3.2 / J3.5 / J3.7 track or J2.2 / J2.5 PPLI from a track (`track_num`, `affiliation`, `lat_deg`, `lon_deg`,
    `alt_baro_ft`, `speed_ms`, `heading_deg`); None for a value that does not fit. The label of the message type is written into the first word."""
    label = next((key for key, name in _5516_LABEL.items() if name == msg_type), None)
    try:
        lat, lon = float(track["lat_deg"]), float(track["lon_deg"])
    except (KeyError, TypeError, ValueError):
        return None
    if label is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    try:
        w = _5516_BitWriter(3)
        w.put(2, 6, label[0]); w.put(8, 4, label[1])
        lat_raw = round(lat / (180.0 / (1 << 24)))
        lon_raw = round(lon / (360.0 / (1 << 26)))
        lon_raw = max(-(1 << 25), min((1 << 25) - 1, lon_raw))
        altitude = track.get("alt_baro_ft")
        alt_raw = None if altitude is None else round((float(altitude) + 100_000) / 100)
        speed = track.get("speed_ms")
        spd_raw = 0 if speed is None else round(float(speed) / 0.514444)
        heading = track.get("heading_deg")
        hdg_raw = 0 if heading is None else round(float(heading) % 360 / (360.0 / 2048.0)) % 2048
        number = int(track.get("track_num", 0))
        if not 0 <= number < 4096:
            return None
        if label[0] == 3:                                            # track: identity, track number, position split over the first two words
            w.put(17, 3, _5516_AFF_CODE.get(track.get("affiliation", "unknown"), 0b011))
            w.put(22, 2, number >> 10); w.put(24, 10, number & 0x3FF)
            w.put(35, 25, lat_raw)
            lon_u = lon_raw & ((1 << 26) - 1)
            w.put(60, 15, lon_u >> 11); w.put(75, 11, lon_u & 0x7FF)
            if alt_raw is not None:
                w.put(86, 11, alt_raw)
            w.put(97, 12, spd_raw); w.put(109, 11, hdg_raw)
        else:                                                        # PPLI: source track number, position in the first word
            w.put(12, 12, number)
            w.put(24, 25, lat_raw)
            w.put(49, 26, lon_raw & ((1 << 26) - 1))
            if alt_raw is not None:
                w.put(86, 10, alt_raw)
            w.put(96, 12, spd_raw); w.put(108, 11, hdg_raw)
    except (ValueError, TypeError, OverflowError):
        return None
    return w.words()


def _5516_encode_jreap(tracks: list[tuple[str, dict]], seq: int = 0) -> bytes | None:
    """One JREAP-C J-series PDU (version 1, type 1, sequence number) holding the words of each (message type, track); None when any track cannot be encoded."""
    payload = b""
    for msg_type, track in tracks:
        words = _5516_encode_words(msg_type, track)
        if words is None:
            return None
        payload += b"".join(words)
    if not payload or not 0 <= seq <= 0xFFFF:
        return None
    return bytes([0x01, 0x01]) + struct.pack(">H", seq) + payload


# How many continuation words each message type needs (after the initial word)
_5516_MSG_WORD_COUNT = {
    "J2.2": 3,
    "J2.5": 3,
    "J3.2": 3,
    "J3.5": 3,
    "J3.7": 3,
}

_5516_MSG_DECODER = {
    "J2.2": _5516_decode_j22,
    "J2.5": _5516_decode_j25,
    "J3.2": _5516_decode_j32,
    "J3.5": _5516_decode_j35,
    "J3.7": _5516_decode_j37,
}

_5516_MSG_DOMAIN = {
    "J2.2": "air",
    "J2.5": "sea",
    "J3.2": "air",
    "J3.5": "sea",
    "J3.7": "land",
}


def _5516_hints(track: dict, msg_type: str) -> dict:
    """What the track says about where it belongs: domain and the key tail (affiliation and entity)."""
    domain = track.get("domain") or _5516_MSG_DOMAIN.get(msg_type, "land")
    aff    = track.get("affiliation", "unknown")
    if (domain, aff) not in _5516_TAIL:
        domain, aff = "land", "unknown"
    return {"domain": domain, "tail": _5516_TAIL[(domain, aff)]}


def _5516_decode_packet(data: bytes) -> list:
    """One JREAP-C PDU -> [(track, hints)] for every J-series message it holds that this file reads."""
    try:
        pdu_type, seq, payload = _5516_parse_jreap_header(data)
    except ValueError:
        return []

    if pdu_type != 0x01:  # not J-series data
        return []

    words = _5516_extract_words(payload)
    out = []
    i = 0
    while i < len(words):
        r = _5516_BitReader(words[i])
        jnum, sub = _5516_word_label(r)
        msg_type  = _5516_LABEL.get((jnum, sub))

        if msg_type is None:
            i += 1
            continue

        needed = _5516_MSG_WORD_COUNT.get(msg_type, 1)
        if i + needed > len(words):
            break   # not enough words remaining

        decoder = _5516_MSG_DECODER.get(msg_type)
        if decoder:
            track = decoder(words[i:i + needed])
            if track:
                out.append((track, _5516_hints(track, msg_type)))

        i += needed
    return out


class _5516_Decoder:
    encode = staticmethod(_5516_encode_jreap)

    def __init__(self, options: dict) -> None:
        pass

    def decode(self, data: bytes, origin: str) -> list:
        return _5516_decode_packet(data)


# ============================================================================
# Variants: the route's `variant` option picks one
# ============================================================================

VARIANTS = {
    "4586": _4586_Decoder,
    "4607": _4607_Decoder,
    "4609": _4609_Decoder,
    "5516": _5516_Decoder,
}


def new_decoder(options: dict):
    """The decoder (and encoder: `.encode`) of one STANAG variant; translator/engine.py calls this with the route's options."""
    variant = str(options.get("variant", ""))
    if variant not in VARIANTS:
        raise ValueError("STANAG variant must be one of: {}".format(", ".join(sorted(VARIANTS))))
    return VARIANTS[variant](options)


def sniff(data: bytes, key: str = "", route: dict | None = None) -> bytes | None:
    """The bytes as this variant's route reads them when the key names the variant (a peer's key has 4586, 4607, 4609 or 5516 in it), or,
    for 4609, when the payload is whole MPEG transport-stream packets. None otherwise: these binary formats have no safe signature."""
    variant = str(((route or {}).get("options") or {}).get("variant", {}).get("default", ""))
    if not variant or not data:
        return None
    if variant in key:
        return data
    if variant == "4609" and len(data) % 188 == 0 and all(data[i] == 0x47 for i in range(0, len(data), 188)):
        return data
    return None
