# Where the vectors come from

A vector says what `decode()` must return for one input. Two kinds, named in each file's `source` field:

- **External**: the input bytes and the physical values (position, velocity, altitude, track number, time) come from the conformance vectors of
  USAREUR-AF/goat-transformers (Apache-2.0), which wrote them from public specifications (ASTERIX CAT 062 via open-billie, SAPIENT BSI Flex 335 v2,
  CoT, NVG, GeoJSON RFC 7946). Only inputs and values are used, no code. They are a second reading of the standards, so a mistake in our decoder shows as a
  difference. These found two real bugs on the first run (GeoJSON `id` ignored, GeoJSON altitude dropped); the same run showed that the CAT-062 altitude
  never reached any C2 output (fixed: `geo_alt_m` is now set).
- **Characterization**: the expected values are this repository's decoder output for an input taken from an existing test, checked by hand against the
  input. They pin today's behaviour and catch an accidental change; they do not prove the behaviour is right.

- **Characterization (round trip)**, added 2026-11-16 for the ASTERIX categories 2, 8, 9, 10, 11, 15, 16, 17, 18, 19, 20, 21, 23, 25, 32, 48, 62 (own sample),
  63, 65, 150, 205, 247: the input is what this repository's encoder writes (`tests/test_cat_messages_encode.py`, `tests/test_cat048_encode.py` and a generic
  air track), the expected values are what the decoder reads back, kept only where they match the encoder's input within the format's resolution. A field the
  decoder did not read back is left out of the vector on purpose (CAT-015/017/018/205 lose some of speed, heading, track number; position is only read on
  some categories): they pin the encoder/decoder pair, not the standard.

- **Independent, hand-built (2026-11-16)**: `cat48/independent-hand-built-polar-report.json` and `cat21/independent-hand-built-ads-b-report.json`. The bytes were
  written by hand from the EUROCONTROL CAT-048 and CAT-021 (ed. 2.1) field layouts and scale factors without calling this repository's encoder, and the
  expected values are the physical values those bytes encode, worked out by hand. They are the only CAT-048/CAT-021 vectors that would catch a shared
  encoder/decoder misreading. They agreed with the decoder.
- The round-trip probe also showed what the round-trip vectors had hidden: CAT-011 put its altitude in `geo_alt_ft` and CAT-017/018 their speed in
  `ground_speed_kt`, keys no C2 layer reads (altitude and speed lost). Fixed in `cat.py` (`alt_geom_ft`, `speed_ms` are now set too). CAT-010 and CAT-020
  not reading `geo_alt_m` was not a loss: CAT-010 is surface movement (no altitude) and CAT-020 sets `alt_geom_ft`, which the layers read.

- **Cross-checked with an independent decoder (2026-11-16)**: `tools/asterix-cross-check.py` parses every ASTERIX vector with the `asterix_decoder`
  package (scratch venv). It reads the items of cats 2, 8, 10, 11, 15, 19, 20, 21, 23, 25, 32, 34, 48, 62, 63, 65, 205, 247; for the hand-built CAT-021,
  CAT-048 and CAT-034 and the round-trip CAT-010/011/020/062 frames the values (position, time, altitude, track number, address, speed, heading) equal the
  ones in the vectors (its CAT-034 position differs in the 7th digit: it rounds the 180/2^23 constant). It reads nothing from the frames of cats 9, 16, 17, 18 and 150 because the package has no definition for them.
- CAT-001 and CAT-007 give no record without a radar site (`site_lat`/`site_lon`, `CAT1_RADAR_LAT/LON`): a plot is never given an invented position
  (vectors `polar-plot-without-a-site-is-not-a-track`); CAT-034 emits one status per rotation, on the north marker only.

- **Characterization, every other route (2026-11-16)**: `aartos`, `camera_sites`, `ffi`, `stanag4586`, `stanag4607`, `stanag4609`, `stanag5516`, `cat240` have
  vectors built from this repository's own encoder (or, for aartos and camera_sites, from a hand-written sample payload) and pinned to what the decoder
  returns. No independent source for these formats is in hand (vendor and STANAG documents), so they prove no more than "today's behaviour is kept". STANAG 4586
  needs a profile (`env` in the vector sets `STANAG4586_PROFILE=legacy_ed3_approx`, an approximation: a real VSM needs its own ICD).
- `tests/test_protocol_vectors.py::test_every_route_has_a_vector` fails when a route has no vector, so a new protocol cannot be added without one.

- **Built from the specification files (2026-11-16)**: `tools/asterix-spec-vectors.py --specs docs/references/asterix-specs --write` reads the
  `.ast` file of each category (UAP, item sizes, scale factors), builds one record from the simple fixed items with a distinct raw value per field, and pins every
  field the decoder reports back with the value the specification gives (raw * scale; a factor for the unit the decoder converts to). 22 categories:
  2, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 23, 25, 32, 48, 62, 63, 65, 150, 205, 240, 247. The tool lists what the decoder did not report (message-type tables
  are returned as names, address and identity items as strings, and two items that are alternatives of each other, such as I021/130 and /131 or I240/040 and /041,
  overwrite one another in the decoder: not errors). Not built this way: items that are not simple fixed ones (compound, extended, repetitive, strings), so the
  polar plot categories 1 and 7, 4, 15 and 34 are only covered by the hand-built vectors above.
- **CAT-033, 061, 129, 151, 152, 153, 204, 237, 238, 239, 244, 253**: the input is written by hand from the EUROCONTROL document of the category; more cases in
  `tests/test_cat<N>.py`.
- **CAP**: `cap/independent-oasis-spec-example-polygon.json` is the OASIS CAP 1.2 example alert and polygon, with the time and centre worked out by hand.

Independent vectors (hand-built, built from the specification files, or external from goat-transformers) exist for: the ASTERIX categories above, CAT-004 (alive
message), CAT-034, CoT (one), GeoJSON (one), NVG (one), SAPIENT (the external detection report and a hand-written one: position, altitude, confidence, ids; and the ENU velocity with the units from a registration sent first, in m/s and in km/h: the vector file may carry `before_hex` frames for the same decoder), CAP (one polygon). Everything else is characterization only: aartos,
camera_sites, ffi, stanag4586/4607/4609/5516, cat240 round trip, NFFI, JSON CoT, mission-route, sensor-health, MQTT, generic JSON. For those the only
independent source would be a vendor document or captured traffic that is not in hand; the NFFI notes in EFDI-Allies docs/references hold no sample bytes.
