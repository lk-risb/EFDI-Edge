"""Helpers and tables that several ASTERIX categories of cat.py use unchanged. A category whose version differs keeps its own in cat.py."""

from __future__ import annotations

import math
import struct


CHARSET_6BIT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"

GATOAT = {0: "unknown", 1: "gat", 2: "oat", 3: "not_applicable"}

RVSM = {0: "unknown", 1: "approved", 2: "exempt", 3: "not_approved"}

BDS17_CAPABILITY = (
    "0,5", "0,6", "0,7", "0,8", "0,9", "0,A", "2,0", "2,1",
    "4,0", "4,1", "4,2", "4,3", "4,4", "4,5", "4,8", "5,0",
    "5,1", "5,2", "5,3", "5,4", "5,5", "5,6", "5,F", "6,0",
)

MODE_S_COM = {
    0: "surveillance_only", 1: "comm_a_b", 2: "comm_a_b_uplink_elm",
    3: "comm_a_b_uplink_downlink_elm", 4: "level5_transponder",
}


def parse_fspec(data: bytes, pos: int):
    bits = []
    while pos < len(data):
        byte = data[pos]; pos += 1
        for shift in range(7, 0, -1):
            bits.append(bool(byte & (1 << shift)))
        if not (byte & 0x01):
            break
    return bits, pos


def skip_len_field(data: bytes, pos: int) -> int:
    """Skip an ASTERIX length-prefixed RE/SP item (length includes itself)."""
    if pos >= len(data):
        return len(data)
    length = data[pos]
    return pos + length if length >= 1 and pos + length <= len(data) else len(data)


def polar_to_wgs84(radar_lat: float, radar_lon: float,
                            range_nm: float, azimuth_deg: float):
    """Haversine forward: slant-polar radar plot -> WGS-84 lat/lon."""
    d    = range_nm * 1852.0
    R    = 6_371_000.0
    lat1 = math.radians(radar_lat)
    lon1 = math.radians(radar_lon)
    az   = math.radians(azimuth_deg)
    lat2 = math.asin(math.sin(lat1) * math.cos(d / R) +
                     math.cos(lat1) * math.sin(d / R) * math.cos(az))
    lon2 = lon1 + math.atan2(math.sin(az) * math.sin(d / R) * math.cos(lat1),
                              math.cos(d / R) - math.sin(lat1) * math.sin(lat2))
    return math.degrees(lat2), math.degrees(lon2)


def cartesian_to_wgs84(origin_lat: float, origin_lon: float, x_m: float, y_m: float):
    """Local X=east/Y=north metres to WGS-84 for short-range sites."""
    lat = origin_lat + y_m / 111_320.0
    lon_scale = 111_320.0 * math.cos(math.radians(origin_lat))
    lon = origin_lon + (x_m / lon_scale if lon_scale else 0.0)
    return lat, lon


def decode_fx_repetitive(data: bytes, pos: int) -> tuple[list, int]:
    """FX-chained repetitive: 7 data bits + 1 FX bit per byte (I002/050, 060, 080)."""
    items = []
    while pos < len(data):
        b = data[pos]; pos += 1
        items.append(b >> 1)
        if not (b & 0x01):
            break
    return items, pos


def s24(raw: bytes) -> int:
    v = int.from_bytes(raw, "big")
    return v - (1 << 24) if v & (1 << 23) else v


def s8(b: int) -> int:
    return b - 256 if b & 0x80 else b


def s16(b: bytes) -> int: return struct.unpack(">h", b)[0]


def u16(b: bytes) -> int: return struct.unpack(">H", b)[0]


def s32(b: bytes) -> int: return struct.unpack(">i", b)[0]


def mode1_text(bits: int) -> str:
    """The two digits of a Mode 1 code from its five bits A4 A2 A1 B2 B1: the first goes to 7, the second to 3."""
    return "{}{}".format(bits >> 2 & 7, bits & 3)


def decode_callsign(raw: bytes) -> str:
    """Decode 8-char ICAO 6-bit aircraft identification from 6 bytes (48 bits)."""
    bits = int.from_bytes(raw, "big")
    return "".join(CHARSET_6BIT[(bits >> (i * 6)) & 0x3F]
                   for i in range(7, -1, -1)).strip()


def decode_bds60(mb: bytes) -> dict:
    """BDS 6,0 Heading and Speed Report."""
    v = int.from_bytes(mb[:7], "big")
    def _bit(n):    return (v >> (56 - n)) & 1
    def _uns(a, b): return (v >> (56 - b)) & ((1 << (b - a + 1)) - 1)
    def _sgn(a, b):
        w = b - a + 1; r = _uns(a, b)
        return r - (1 << w) if r >= (1 << (w - 1)) else r
    out = {}
    # See decode_bds50's true_track_deg fix: same off-by-one-bit
    # truncation, same fix (11 bits, 360/2048 scale).
    if _bit(1):  out["mag_hdg_deg"]  = round(_uns(2, 12) * 360.0 / 2048.0, 2)
    if _bit(13): out["ias_kt"]       = _uns(14, 23)
    if _bit(24): out["mach"]         = round(_uns(25, 34) * 2.048 / 512.0, 3)
    if _bit(35): out["baro_vr_fpm"]  = _sgn(36, 45) * 32
    if _bit(46): out["ivv_fpm"]      = _sgn(47, 56) * 32
    return out


def decode_bds40(mb: bytes) -> dict:
    """BDS 4,0 Selected Vertical Intention."""
    v = int.from_bytes(mb[:7], "big")
    def _bit(n):    return (v >> (56 - n)) & 1
    def _uns(a, b): return (v >> (56 - b)) & ((1 << (b - a + 1)) - 1)
    out = {}
    if _bit(1):  out["sel_alt_mcp_ft"]  = _uns(2, 13) * 16
    if _bit(14): out["sel_alt_fms_ft"]  = _uns(15, 26) * 16
    if _bit(27): out["baro_setting_mb"] = round(_uns(28, 39) * 0.1 + 800.0, 1)
    # MCP mode bits share ONE status gate (bit 48), not three independent
    # self-gating bits — bits 40-42 (the old positions here) are the
    # ASTERIX/ICAO Doc 9871 reserved range (39-46, "must be zero"), so this
    # previously read always-zero spare bits instead of the real vnav/alt-
    # hold/approach flags at bits 49-51 (verified against pyModeS's
    # bds40.py).
    if _bit(48):
        if _bit(49): out["vnav_active"]     = True
        if _bit(50): out["alt_hold"]        = True
        if _bit(51): out["approach_mode"]   = True
    return out


def decode_bds30(mb: bytes) -> dict:
    """BDS 3,0 ACAS Resolution Advisory (shared by I048/260, I062/380 sub-10, I020/250)."""
    if len(mb) < 7:
        return {}
    v = int.from_bytes(mb[:7], "big")
    def _bit(n): return (v >> (56 - n)) & 1
    # Bit positions verified against pyModeS's bds30.py: ARA[0] (any RA
    # active) at bit 9, ARA[1] (corrective) at bit 10, ARA[2] (downward
    # sense) at bit 11, RA-terminated at bit 27, multiple-threat at bit 28
    # (1-indexed from the payload MSB). The previous bits 5/6/15/16 line up
    # with none of these — a genuine active TCAS Resolution Advisory
    # (CLIMB/DESCEND) could be missed or misreported entirely.
    if not _bit(9):
        return {}
    out: dict = {"acas_ra_active": True, "acas_ra_hex": format(v, "014x")}
    corrective = bool(_bit(10))
    downward   = bool(_bit(11))
    if corrective:
        out["acas_ra_sense"]     = "DESCEND" if downward else "CLIMB"
        out["acas_ra_corrective"] = True
    out["acas_ra_terminated"]  = bool(_bit(27))
    out["acas_multi_threat"]   = bool(_bit(28))
    return out


# BDS 1,0/1,7 bit layouts: pyModeS src/pyModeS/decoder/bds/bds10.py and
# bds17.py (github.com/junzis/pyModeS) — see docs/references/asterix-specs/ASTERIX.md.
def decode_bds10(mb: bytes) -> dict:
    """BDS 1,0 Data Link Capability Report."""
    v = int.from_bytes(mb[:7], "big")
    def _bit(n): return (v >> (56 - n)) & 1
    def _uns(a, b): return (v >> (56 - b)) & ((1 << (b - a + 1)) - 1)
    return {
        "dlc_continuation_flag": bool(_bit(9)),
        "overlay_command_capability": bool(_bit(15)),
        "acas_operational": bool(_bit(16)),
        "mode_s_subnetwork_version": _uns(17, 23),
        "transponder_level5": bool(_bit(24)),
        "mode_s_specific_services": bool(_bit(25)),
        "uplink_elm_throughput": _uns(26, 28),
        "downlink_elm_throughput": _uns(29, 32),
        "aircraft_id_capability": bool(_bit(33)),
        "squitter_capability": bool(_bit(34)),
        "surveillance_id_capability": bool(_bit(35)),
        "common_usage_gicb_capability": bool(_bit(36)),
        "acas_hybrid_surveillance": bool(_bit(37)),
        "acas_resolution_advisory": bool(_bit(38)),
        "acas_rtca_version": _uns(39, 40),
        "dte_status": _uns(41, 56),
    }


def decode_bds17(mb: bytes) -> dict:
    """BDS 1,7 Common Usage GICB Capability Report — which registers this
    transponder actually supports for ground-initiated Comm-B extraction."""
    v = int.from_bytes(mb[:7], "big")
    return {"supported_bds": [code for i, code in enumerate(BDS17_CAPABILITY)
                               if (v >> (56 - (i + 1))) & 1]}


def signed_bits(value: int, width: int) -> int:
    sign = 1 << (width - 1)
    return value - (1 << width) if value & sign else value


def s24_indexed(b: bytes) -> int:
    """Sign-extend a 3-byte big-endian integer."""
    raw = (b[0] << 16) | (b[1] << 8) | b[2]
    return raw - (1 << 24) if raw >= (1 << 23) else raw


def presence(data: bytes, pos: int, maximum: int) -> tuple[list[bool], int]:
    """Read all compound primary-subfield octets before their payloads."""
    present: list[bool] = []
    for _ in range(maximum):
        if pos >= len(data):
            raise ValueError("truncated ASTERIX compound presence map")
        byte = data[pos]; pos += 1
        present.extend(bool(byte & (1 << shift)) for shift in range(7, 0, -1))
        if not byte & 1:
            return present, pos
    if data[pos - 1] & 1:
        raise ValueError("unsupported ASTERIX compound presence extension")
    return present, pos


def encode_fspec(frns: list[int]) -> bytes:
    octets = [0] * ((max(frns) + 6) // 7)
    for frn in frns:
        octets[(frn - 1) // 7] |= 1 << (7 - ((frn - 1) % 7))
    for index in range(len(octets) - 1):
        octets[index] |= 1
    return bytes(octets)


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def decode_bds50(mb: bytes) -> dict:
    """BDS 5,0 Track and Turn Report."""
    v = int.from_bytes(mb[:7], "big")
    def _bit(n):    return (v >> (56 - n)) & 1
    def _uns(a, b): return (v >> (56 - b)) & ((1 << (b - a + 1)) - 1)
    def _sgn(a, b):
        w = b - a + 1; r = _uns(a, b)
        return r - (1 << w) if r >= (1 << (w - 1)) else r
    out = {}
    if _bit(1):  out["roll_deg"]         = round(_sgn(2, 11) * 45.0 / 256.0, 1)
    # bits 13-23 (11 bits: sign + 10-bit magnitude), not 13-22 — reading one
    # bit short truncated the field's true LSB, losing a factor of 2 of
    # resolution (verified against pyModeS's bds50.py: its 90/512-scaled
    # sign+10-bit encoding is numerically identical to this field's full 11
    # bits reinterpreted as unsigned and scaled by 360/2048 — two's-
    # complement wraparound of a circular quantity IS its own correctly-
    # wrapped positive angle, mod 2**11 — so this is a precision fix, not a
    # direction/sign bug).
    if _bit(12): out["true_track_deg"]   = round(_uns(13, 23) * 360.0 / 2048.0, 2)
    if _bit(24): out["bds_gs_kt"]        = round(_uns(25, 34) * 2.0, 0)
    if _bit(35): out["track_rate_degs"]  = round(_sgn(36, 45) * 8.0 / 256.0, 2)
    if _bit(46): out["tas_kt"]           = round(_uns(47, 56) * 2.0, 0)
    return out


def u32(b: bytes) -> int: return struct.unpack(">I", b)[0]


def gillham_to_ft(code: int) -> int | None:
    """Feet from the first two octets of I020/100 or I048/100: V, G, two spare bits, then the pulses C1 A1 C2 A2 C4 A4 B1 D1 B2 D2 B4 D4 in
    Gray code. None when not validated, garbled or impossible. D1 is always 0 in a height but keeps its place. The parity mirror of the 100 ft
    count and the raw 7 that means 5 follow readsb (mode_ac.c) and pyModeS (_altcode.py)."""
    v = (code >> 15) & 1
    g = (code >> 14) & 1
    if v or g:
        return None
    # bits 13-12 are the 2 spare bits between G and ModeC; skip them.
    c1 = (code >> 11) & 1
    a1 = (code >> 10) & 1
    c2 = (code >> 9) & 1
    a2 = (code >> 8) & 1
    c4 = (code >> 7) & 1
    a4 = (code >> 6) & 1
    b1 = (code >> 5) & 1
    d1 = (code >> 4) & 1
    b2 = (code >> 3) & 1
    d2 = (code >> 2) & 1
    b4 = (code >> 1) & 1
    d4 = code & 1
    if d1:
        return None

    def _gray_fold(bits: list[int]) -> int:
        """Reflected-Gray-code -> binary, MSB-first bit list."""
        out = 0
        acc = 0
        for bit in bits:
            acc ^= bit
            out = (out << 1) | acc
        return out

    n_c = _gray_fold([c1, c2, c4])          # 100ft group, pre-remap
    if n_c in (0, 5, 6):
        return None
    if n_c == 7:
        n_c = 5
    n500 = _gray_fold([d2, d4, a1, a2, a4, b1, b2, b4])   # 500ft group
    if n500 % 2:
        n_c = 6 - n_c
    return n500 * 500 + n_c * 100 - 1300
