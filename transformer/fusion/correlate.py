"""correlate.py - which tracks of different sources describe one object: pure, standard library only, deterministic.

The method is the `assign` method of the public correlate specification of USAREUR-AF/goat-processors (spec/correlate.md 0.8 and
spec/correlate-assign.md 0.6, Apache-2.0), written here from that specification, not from any of its engines:

  * every track keeps a two-model Kalman filter (a quiet and a maneuvering constant-velocity model, mixed as an interacting multiple model
    filter), so a turning target stays inside its predicted region; a report far outside the prediction restarts the filter (a sensor's
    track number moved to another object);
  * two tracks are compared in units of their combined uncertainty (the squared Mahalanobis distance d2), built from each report's own
    position error (`ce`, one sigma, metres), so a precise source gets a tight gate and a noisy one a wide gate;
  * one position offset and one clock offset are learned per pair of sources from the tracks they already share, so a sensor a few
    hundred metres off, or a clock a few hundred milliseconds off (an offset along the track that grows with speed), still joins;
  * at each tick all the tracks one source reported since the previous tick are placed at once, by an exact least-cost assignment, into
    system tracks (one per object, at most one track per source), so one close track cannot take another's match;
  * a system track's estimate combines its members weighted by their uncertainty;
  * every test is a trace record (what was compared, the value, the limit, the result) and snapshot() returns the whole state.

Not taken: the multi-tick window with several histories (`window`, `hypotheses`, `margin`) and the clock quality keys of the report.

The caller adds its own hard rules through `veto(a, b)`: a pair it vetoes is never in one system track, whatever the distance. Times are
seconds; the only clock is the time given to ingest() and tick().
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

R_EARTH = 6371008.8
_BIG = 1e12                  # a forbidden assignment entry
_REANCHOR_M = 50_000.0       # a filter's plane is moved to its current position beyond this distance from its anchor
_CELL_DEG = 0.1              # candidate search: entities are indexed by 0.1 degree cells (about 6 to 11 km), the 3 x 3 around a row are searched


@dataclass
class Params:
    """One set of settings. Values per dimension ("air" or anything else, "surface") where a dimension matters."""
    q_quiet: float = 1.0                 # acceleration variance of the quiet model, m2/s4
    q_maneuver: float = 400.0            # of the maneuvering model
    p_enter: float = 0.05                # per second: a quiet target starts to maneuver
    p_leave: float = 0.1                 # per second: a maneuvering target goes quiet
    vel_sigma_ms: float = 5.0            # error of a reported velocity
    unknown_vel_ms: dict = field(default_factory=lambda: {"air": 100.0, "surface": 15.0})
    default_ce_m: dict = field(default_factory=lambda: {"air": 50.0, "surface": 10.0})
    restart_gate: float = 200.0          # d2 of a report against its own prediction beyond which the filter starts again
    gate: float = 18.42                  # d2 against every member of a system track (chi-square, 2 degrees of freedom, 0.01 %)
    new_cost: float = 9.21               # cost of staying alone (2 degrees of freedom, 1 %): a join must cost less
    keep_bonus: float = 2.0              # the current choice is favoured by this much
    stale_s: float = 30.0                # a track not heard for this long leaves its system track and is forgotten
    bias_sigma_m: dict = field(default_factory=lambda: {"air": 300.0, "surface": 0.0})   # prior sensor offset; 0 = no offset is learned
    bias_floor_m: float = 10.0
    bias_gate: float = 13.82             # a pair whose residual exceeds this (2 degrees of freedom, 0.1 %) does not teach the offset
    time_sigma_s: float = 0.5            # prior clock offset between two sources; 0 = none is learned
    trace_max: int = 0                   # trace records kept (0 = none)


def _dim_key(dim: str) -> str:
    return "air" if dim == "air" else "surface"


def _to_plane(lat, lon, lat0, lon0):
    dlon = (lon - lon0 + 180.0) % 360.0 - 180.0
    return (R_EARTH * math.radians(dlon) * math.cos(math.radians(lat0)), R_EARTH * math.radians(lat - lat0))


def _to_deg(east, north, lat0, lon0):
    lat = lat0 + math.degrees(north / R_EARTH)
    lon = lon0 + math.degrees(east / (R_EARTH * math.cos(math.radians(lat0))))
    return lat, (lon + 180.0) % 360.0 - 180.0


# One axis of a constant-velocity filter: [p, v, pp, pv, vv].

def _predict(a, dt, q):
    p, v, pp, pv, vv = a
    return [p + v * dt, v, pp + 2 * dt * pv + dt * dt * vv + q * dt ** 4 / 4, pv + dt * vv + q * dt ** 3 / 2, vv + q * dt * dt]


def _update_pos(a, z, r):
    p, v, pp, pv, vv = a
    s = pp + r
    k1, k2, y = pp / s, pv / s, z - p
    return [p + k1 * y, v + k2 * y, (1 - k1) * pp, (1 - k1) * pv, vv - k2 * pv], y, s


def _update_vel(a, z, r):
    p, v, pp, pv, vv = a
    s = vv + r
    k1, k2, y = pv / s, vv / s, z - v
    return [p + k1 * y, v + k2 * y, pp - k1 * pv, (1 - k2) * pv, (1 - k2) * vv], y, s


def _blend(w1, a1, w2, a2):
    p = w1 * a1[0] + w2 * a2[0]
    v = w1 * a1[1] + w2 * a2[1]
    d1, e1, d2, e2 = a1[0] - p, a1[1] - v, a2[0] - p, a2[1] - v
    return [p, v, w1 * (a1[2] + d1 * d1) + w2 * (a2[2] + d2 * d2), w1 * (a1[3] + d1 * e1) + w2 * (a2[3] + d2 * e2),
            w1 * (a1[4] + e1 * e1) + w2 * (a2[4] + e2 * e2)]


class Entity:
    """One source's track of one object: its filter (two models, east and north axes) in a plane anchored near it, and its last facts."""
    __slots__ = ("key", "source", "dim", "attrs", "lat0", "lon0", "models", "mu", "t", "r", "cell", "since_tick", "_pc")

    def __init__(self, key, source, dim, attrs):
        self.key, self.source, self.dim, self.attrs = key, source, dim, attrs
        self.lat0 = self.lon0 = 0.0
        self.models: list = []           # [model quiet, model maneuver], each [east axis, north axis]
        self.mu = [1.0, 0.0]
        self.t = 0.0
        self.r = 0.0                     # last report's position variance (each axis)
        self.cell = None
        self.since_tick = False
        self._pc = None                  # (t, prediction): the last prediction, reused until the filter changes (never mutated)

    def combined(self):
        return [_blend(self.mu[0], self.models[0][i], self.mu[1], self.models[1][i]) for i in (0, 1)]

    def predict(self, t, p: Params):
        """The combined filter predicted to t (a copy), in this entity's plane."""
        if self._pc is not None and self._pc[0] == t:
            return self._pc[1]
        dt = t - self.t
        q = (p.q_quiet, p.q_maneuver)
        out = [_blend(self.mu[0], _predict(self.models[0][i], dt, q[0]), self.mu[1], _predict(self.models[1][i], dt, q[1]))
               for i in (0, 1)]
        self._pc = (t, out)
        return out


class Correlator:
    def __init__(self, params: Params | None = None, veto=None):
        self.p = params or Params()
        self.veto = veto or (lambda a, b: None)      # veto(entity_a, entity_b) -> reason or None
        self.entities: dict = {}
        self.systems: dict = {}                      # name -> set of keys
        self.system_of: dict = {}                    # key -> name
        self._order: dict = {}                       # name -> creation number
        self.next_system = 1
        self.reported: list = []                     # keys with a report since the previous tick, in call order
        self.restarted: set = set()
        self.bias: dict = {}                         # "<dim>:<S>|<T>" -> state
        self.trace = deque(maxlen=max(1, self.p.trace_max))
        self._cells: dict = {}
        self._next_stale = -math.inf
        self.at = None                               # the time comparisons are made at: the last tick (each track predicted once per tick)

    # -- reports -------------------------------------------------------------------------------------------------------------------

    def _rec(self, **record):
        if self.p.trace_max:
            self.trace.append(record)

    def ingest(self, key, source, dim, t, lat, lon, ce=None, course=None, speed=None, attrs=None) -> bool:
        """One report. False when it is refused (older than the track's last report). A key seen with another source starts again."""
        p = self.p
        ent = self.entities.get(key)
        if ent is not None and (ent.source != source or _dim_key(ent.dim) != _dim_key(dim)):
            self.forget(key)
            ent = None
        if ent is not None and t < ent.t:
            self._rec(stage="reject", a=key, b=None, test="out-of-order", value=t, limit=ent.t, **{"pass": False})
            return False
        dk = _dim_key(dim)
        ce = ce if ce and ce > 0 else p.default_ce_m[dk]
        r = ce * ce
        vel = None
        if course is not None and speed is not None:
            vel = (speed * math.sin(math.radians(course)), speed * math.cos(math.radians(course)))
        if ent is None:
            ent = self.entities[key] = Entity(key, source, dim, attrs or {})
            self._start(ent, t, lat, lon, r, vel)
        else:
            ent.attrs = attrs or {}
            ent.dim = dim
            e, n = _to_plane(lat, lon, ent.lat0, ent.lon0)
            pred = ent.predict(t, p)
            d2 = (e - pred[0][0]) ** 2 / (pred[0][2] + r) + (n - pred[1][0]) ** 2 / (pred[1][2] + r)
            ok = d2 < p.restart_gate
            self._rec(stage="filter", a=key, b=None, test="restart", value=d2, limit=p.restart_gate, **{"pass": ok})
            if ok:
                self._update(ent, t, e, n, r, vel)
            else:
                self._start(ent, t, lat, lon, r, vel)
                self.restarted.add(key)
        if not ent.since_tick:
            ent.since_tick = True
            self.reported.append(key)
        self._index(ent, lat, lon)
        return True

    def _start(self, ent, t, lat, lon, r, vel):
        p = self.p
        vv = p.vel_sigma_ms ** 2 if vel else p.unknown_vel_ms[_dim_key(ent.dim)] ** 2
        ent.lat0, ent.lon0, ent.t, ent.r = lat, lon, t, r
        ent._pc = None
        axes = [[0.0, vel[i] if vel else 0.0, r, 0.0, vv] for i in (0, 1)]
        ent.models = [[list(a) for a in axes], [list(a) for a in axes]]
        s = p.p_enter + p.p_leave
        ent.mu = [p.p_leave / s, p.p_enter / s]

    def _update(self, ent, t, e, n, r, vel):
        p = self.p
        dt = t - ent.t
        s = p.p_enter + p.p_leave
        lsw = math.pow(1 - s, dt) if s < 1 else 0.0
        t12, t21 = p.p_enter / s * (1 - lsw), p.p_leave / s * (1 - lsw)
        trans = ((1 - t12, t12), (t21, 1 - t21))                      # trans[i][j]: model j at the end given model i at the start
        mu = ent.mu
        c = [trans[0][j] * mu[0] + trans[1][j] * mu[1] for j in (0, 1)]
        mixed = []
        for j in (0, 1):
            if c[j] == 0:
                mixed.append(ent.models[j])
                continue
            w1, w2 = trans[0][j] * mu[0] / c[j], trans[1][j] * mu[1] / c[j]
            mixed.append([_blend(w1, ent.models[0][i], w2, ent.models[1][i]) for i in (0, 1)])
        lam, models = [], []
        for j, q in ((0, p.q_quiet), (1, p.q_maneuver)):
            axes, g = [], 0.0
            for i, z in ((0, e), (1, n)):
                a, y, sv = _update_pos(_predict(mixed[j][i], dt, q), z, r)
                g += y * y / sv + math.log(sv)
                axes.append(a)
            if vel:
                for i in (0, 1):
                    axes[i], y, sv = _update_vel(axes[i], vel[i], p.vel_sigma_ms ** 2)
                    g += y * y / sv + math.log(sv)
            models.append(axes)
            lam.append(-0.5 * g)
        m = max(lam[j] for j in (0, 1) if c[j] > 0)
        ex = [c[j] * math.exp(lam[j] - m) if c[j] > 0 else 0.0 for j in (0, 1)]
        tot = ex[0] + ex[1]
        ent.models, ent.mu, ent.t, ent.r = models, [ex[0] / tot, ex[1] / tot], t, r
        ent._pc = None
        self._rec(stage="filter", a=ent.key, b="maneuver", test="mode", value=ent.mu[1], limit=None, **{"pass": True})
        comb = ent.combined()
        if math.hypot(comb[0][0], comb[1][0]) > _REANCHOR_M:            # keep the plane small: move its anchor to the track
            lat, lon = _to_deg(comb[0][0], comb[1][0], ent.lat0, ent.lon0)
            de, dn = comb[0][0], comb[1][0]
            for mdl in ent.models:
                mdl[0][0] -= de
                mdl[1][0] -= dn
            ent.lat0, ent.lon0 = lat, lon
            ent._pc = None

    def _index(self, ent, lat, lon):
        cell = (int(math.floor(lat / _CELL_DEG)), int(math.floor(lon / _CELL_DEG)))
        if cell != ent.cell:
            if ent.cell is not None:
                self._cells.get(ent.cell, set()).discard(ent.key)
            self._cells.setdefault(cell, set()).add(ent.key)
            ent.cell = cell

    def forget(self, key):
        ent = self.entities.pop(key, None)
        if ent is None:
            return
        if ent.cell is not None:
            self._cells.get(ent.cell, set()).discard(key)
        self._leave(key, "forget")
        self.restarted.discard(key)

    # -- geometry ---------------------------------------------------------------------------------------------------------------------

    def position(self, key, t):
        """(lat, lon) of an entity's filter predicted to t."""
        ent = self.entities[key]
        pr = ent.predict(t, self.p)
        return _to_deg(pr[0][0], pr[1][0], ent.lat0, ent.lon0)

    def _in_plane(self, ent, t, ref, moved=True):
        """Entity `ent` predicted to t, in `ref`'s plane: [[p, v, pp] east, [p, v, pp] north]; moved into ref's source frame when the
        sources differ and an offset is learned for them."""
        pr = ent.predict(t, self.p)
        if ent is ref:
            return [[pr[i][0], pr[i][1], pr[i][2]] for i in (0, 1)]
        lat, lon = _to_deg(pr[0][0], pr[1][0], ent.lat0, ent.lon0)
        e, n = _to_plane(lat, lon, ref.lat0, ref.lon0)
        out = [[e, pr[0][1], pr[0][2]], [n, pr[1][1], pr[1][2]]]
        if moved and ent.source != ref.source:
            sigma = self.p.bias_sigma_m[_dim_key(ref.dim)]
            if sigma > 0:
                first, second = sorted((ent.source, ref.source))
                st = self.bias.get(self._bias_key(ref.dim, first, second))
                o = st["o"] if st else (0.0, 0.0)
                tau = st["tau"] if st else 0.0
                var = st["var"] if st else sigma * sigma
                sign = 1.0 if ent.source == first else -1.0               # o: where the second source sits relative to the first
                for i in (0, 1):
                    out[i][0] += sign * (o[i] - out[i][1] * tau)
                    out[i][2] += var
        return out

    def _bias_key(self, dim, first, second):
        return "%s:%s|%s" % (_dim_key(dim), first, second)

    def pair_d2(self, a, b, t=None):
        """Test d2 of entity a against b moved into a's frame, both predicted to t (default: the tick being decided, else a's time).
        a's variance is its report variance, or its own predicted variance once that is larger (t after a's report)."""
        t = (self.at if self.at is not None else a.t) if t is None else t
        pa = self._in_plane(a, t, a)
        pb = self._in_plane(b, t, a)
        return sum((pa[i][0] - pb[i][0]) ** 2 / (pb[i][2] + max(a.r, pa[i][2])) for i in (0, 1))

    def _fused(self, members, t, ref, moved=True):
        """Inverse-variance combination of `members` predicted to t, in ref's plane: [[p, v, pp, vv] per axis]."""
        out = []
        for i in (0, 1):
            wp = sp = 0.0
            for m in members:
                x = self._in_plane(m, t, ref, moved)[i]
                wp += 1.0 / x[2]
                sp += x[0] / x[2]
            pp = 1.0 / wp
            out.append([pp * sp, 0.0, pp])
        for i in (0, 1):                                            # velocity, weighted by the velocity variance
            wv = sv = 0.0
            for m in members:
                pr = m.predict(t, self.p)[i]
                wv += 1.0 / pr[4]
                sv += pr[1] / pr[4]
            out[i][1] = sv / wv
        return out

    def _cost(self, a, others):
        t = self.at if self.at is not None else a.t
        f = self._fused(others, t, a)
        pa = self._in_plane(a, t, a)
        return sum((pa[i][0] - f[i][0]) ** 2 / (pa[i][2] + f[i][2]) for i in (0, 1))

    def estimate(self, name, t):
        """A system track's combined estimate at t (no member moved): lat, lon, ce_m (one sigma), course, speed_ms."""
        members = [self.entities[k] for k in sorted(self.systems[name])]
        ref = members[0]
        f = self._fused(members, t, ref, moved=False)
        lat, lon = _to_deg(f[0][0], f[1][0], ref.lat0, ref.lon0)
        ve, vn = f[0][1], f[1][1]
        return {"lat": lat, "lon": lon, "ce_m": math.sqrt((f[0][2] + f[1][2]) / 2), "course": math.degrees(math.atan2(ve, vn)) % 360.0,
                "speed_ms": math.hypot(ve, vn)}

    # -- memberships ------------------------------------------------------------------------------------------------------------------

    def _leave(self, key, reason):
        name = self.system_of.pop(key, None)
        if name is None:
            return
        members = self.systems[name]
        members.discard(key)
        self._rec(stage="event", a=key, b=name, test="leave", value=reason, limit=None, **{"pass": True})
        if not members:
            del self.systems[name]
            del self._order[name]

    def _join(self, key, name):
        if name is None:
            name = "s%d" % self.next_system
            self.next_system += 1
            self.systems[name] = set()
            self._order[name] = self.next_system
        self.systems[name].add(key)
        self.system_of[key] = name
        self._rec(stage="event", a=key, b=name, test="join", value=None, limit=None, **{"pass": True})

    def _near(self, ent):
        if ent.cell is None:
            return ()
        ci, cj = ent.cell
        out = []
        cells = self._cells
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                found = cells.get((ci + di, cj + dj))
                if found:
                    out.extend(found)
        return out

    # -- tick -------------------------------------------------------------------------------------------------------------------------

    def tick(self, now) -> list:
        """Place every track reported since the previous tick; returns the keys whose system track changed."""
        p = self.p
        self.at = now
        if now >= self._next_stale:                                 # at most once a second of input time: the scan walks every track
            self._next_stale = now + 1.0
            for key in sorted(k for k, e in self.entities.items() if now - e.t > p.stale_s):
                self._rec(stage="event", a=key, b=None, test="drop", value=now - self.entities[key].t, limit=p.stale_s, **{"pass": True})
                self.forget(key)
        for key in sorted(self.restarted):
            if key in self.entities:
                self._leave(key, "restart")
                self._join(key, None)
        self.restarted.clear()
        rows = [k for k in self.reported if k in self.entities]
        for key in rows:
            self.entities[key].since_tick = False
        self.reported = []
        changed = []
        by_source: dict = {}
        for key in rows:
            by_source.setdefault(self.entities[key].source, []).append(key)
        for source in sorted(by_source):
            changed.extend(self._assign_source(source, sorted(by_source[source])))
        self._learn_bias(rows, now)
        return changed

    def _assign_source(self, source, keys):
        p = self.p
        rows = [self.entities[k] for k in keys]
        rowset = set(keys)
        cols: dict = {}                                             # column -> its others (None: not a column for this source)
        entries = {}
        for a in rows:                                              # each row is tested against the columns near it only
            near = []
            for k in [a.key] + list(self._near(a)):
                name = self.system_of.get(k)
                if name is None or name in near:
                    continue
                if name not in cols:
                    others = [self.entities[m] for m in sorted(self.systems[name]) if m not in rowset]
                    cols[name] = others if others and all(o.source != source for o in others) else None
                if cols[name] is not None:
                    near.append(name)
            for name in sorted(near, key=lambda n: self._order[n]):
                cost = self._entry(a, name, cols[name])
                if cost is not None:
                    entries[(a.key, name)] = cost
        # Components: rows that share a column are solved together, each by an exact least-cost assignment.
        parent = {k: k for k in keys}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        by_col: dict = {}
        cols_of: dict = {}
        for (k, name) in entries:
            by_col.setdefault(name, []).append(k)
            cols_of.setdefault(k, set()).add(name)
        for ks in by_col.values():
            for k in ks[1:]:
                parent[find(k)] = find(ks[0])
        comps: dict = {}
        for k in keys:
            comps.setdefault(find(k), []).append(k)
        changed = []
        for comp in comps.values():
            comp_cols = sorted(set().union(*(cols_of.get(k, set()) for k in comp)), key=lambda n: self._order[n])
            choice = self._solve(comp, comp_cols, entries)
            for k in comp:
                chosen = choice[k]
                current = self.system_of.get(k)
                value = entries.get((k, chosen)) if chosen != "alone" else self._alone_cost(k)
                self._rec(stage="assign", a=k, b=chosen, test="choice", value=value, limit=p.new_cost, **{"pass": True})
                if chosen == "alone":
                    if current is not None and len(self.systems[current]) == 1:
                        continue
                    self._leave(k, "assign")
                    self._join(k, None)
                elif chosen != current:
                    self._leave(k, "assign")
                    self._join(k, chosen)
                else:
                    continue
                changed.append(k)
        return changed

    def _alone_cost(self, key):
        name = self.system_of.get(key)
        alone = name is not None and len(self.systems[name]) == 1
        return self.p.new_cost - (self.p.keep_bonus if alone else 0.0)

    def _entry(self, a, name, others):
        """The cost of `a` joining system track `name` (whose other members are `others`), or None when a test forbids it."""
        p = self.p
        for o in others:
            reason = self.veto(a, o)
            if reason:
                self._rec(stage="gate", a=a.key, b=o.key, test="veto", value=reason, limit=None, **{"pass": False})
                return None
            d2 = self.pair_d2(a, o)
            ok = d2 < p.gate
            self._rec(stage="gate", a=a.key, b=o.key, test="mahalanobis", value=d2, limit=p.gate, **{"pass": ok})
            if not ok:
                return None
        cost = self._cost(a, others) - (p.keep_bonus if self.system_of.get(a.key) == name else 0.0)
        self._rec(stage="assign", a=a.key, b=name, test="cost", value=cost, limit=None, **{"pass": True})
        return cost

    def _solve(self, comp, cols, entries):
        """Least-cost assignment of the rows `comp` to `cols` or each row's own 'alone' (Hungarian method, rows <= columns)."""
        n = len(comp)
        m = len(cols) + n
        cost = [[_BIG] * m for _ in range(n)]
        for i, k in enumerate(comp):
            for j, name in enumerate(cols):
                if (k, name) in entries:
                    cost[i][j] = entries[(k, name)]
            cost[i][len(cols) + i] = self._alone_cost(k)
        assign = _hungarian(cost)
        out = {}
        for i, k in enumerate(comp):
            j = assign[i]
            out[k] = cols[j] if j < len(cols) and cost[i][j] < _BIG else "alone"
        return out

    # -- sensor offsets -----------------------------------------------------------------------------------------------------------------

    def _learn_bias(self, rows, now):
        p = self.p
        if not rows:
            return
        rowset = set(rows)
        names = sorted({self.system_of[k] for k in rows if k in self.system_of}, key=lambda n: self._order[n])
        for name in names:
            members = sorted(self.systems[name])
            for i, x in enumerate(members):
                for y in members[i + 1:]:
                    ex, ey = self.entities[x], self.entities[y]
                    if ex.source == ey.source or not (x in rowset or y in rowset):
                        continue
                    sigma = p.bias_sigma_m[_dim_key(ex.dim)]
                    if sigma <= 0:
                        continue
                    es, et = (ex, ey) if ex.source < ey.source else (ey, ex)
                    key = self._bias_key(es.dim, es.source, et.source)
                    st = self.bias.get(key) or {"o": (0.0, 0.0), "tau": 0.0, "var": sigma * sigma, "n": 0, "S": [0.0] * 8}
                    ps = self._in_plane(es, now, es, moved=False)
                    pt = self._in_plane(et, now, es, moved=False)
                    y_ = [pt[i][0] - ps[i][0] for i in (0, 1)]
                    r = [ps[i][2] + pt[i][2] for i in (0, 1)]
                    v = [(ps[i][1] + pt[i][1]) / 2 for i in (0, 1)]
                    tau = st["tau"] if p.time_sigma_s > 0 else 0.0
                    d2 = sum((y_[i] - (st["o"][i] - v[i] * tau)) ** 2 / (st["var"] + r[i]) for i in (0, 1))
                    ok = d2 < p.bias_gate
                    if ok:
                        st["n"] += 1
                        st["var"] = max(sigma * sigma / (st["n"] + 1), p.bias_floor_m ** 2)
                        we, wn = 1.0 / r[0], 1.0 / r[1]
                        s = st["S"]
                        s[0] += we
                        s[1] += wn
                        s[2] += we * v[0]
                        s[3] += wn * v[1]
                        s[4] += we * v[0] * v[0] + wn * v[1] * v[1]
                        s[5] += we * y_[0]
                        s[6] += wn * y_[1]
                        s[7] += we * v[0] * y_[0] + wn * v[1] * y_[1]
                        po = 1.0 / (sigma * sigma)
                        a11, a22, a13, a23 = po + s[0], po + s[1], -s[2], -s[3]
                        b1, b2, b3 = s[5], s[6], -s[7]
                        if p.time_sigma_s > 0:
                            a33 = 1.0 / (p.time_sigma_s ** 2) + s[4]
                            tau = (b3 - a13 * b1 / a11 - a23 * b2 / a22) / (a33 - a13 * a13 / a11 - a23 * a23 / a22)
                        else:
                            tau = 0.0
                        st["tau"] = tau
                        st["o"] = ((b1 - a13 * tau) / a11, (b2 - a23 * tau) / a22)
                        self.bias[key] = st
                    self._rec(stage="bias", a=x, b=y, test="offset", value=d2, limit=p.bias_gate, east=st["o"][0], north=st["o"][1],
                              var=st["var"], pairs=st["n"], time_offset_ms=st["tau"] * 1000.0, **{"pass": ok})

    # -- state ------------------------------------------------------------------------------------------------------------------------

    def snapshot(self) -> dict:
        """The whole state, JSON-ready."""
        return {
            "entities": {k: {"source": e.source, "dim": e.dim, "t": e.t, "anchor": [e.lat0, e.lon0], "mu": list(e.mu),
                             "models": e.models, "system": self.system_of.get(k)} for k, e in sorted(self.entities.items())},
            "systems": {n: sorted(m) for n, m in sorted(self.systems.items(), key=lambda x: self._order[x[0]])},
            "next_system": self.next_system,
            "bias": {k: {"east": v["o"][0], "north": v["o"][1], "var": v["var"], "pairs": v["n"], "time_offset_ms": v["tau"] * 1000.0}
                     for k, v in sorted(self.bias.items())},
        }


def _hungarian(cost):
    """Minimum-cost assignment for an n x m matrix with n <= m: returns the column of each row (potentials method, O(n^2 m))."""
    n, m = len(cost), len(cost[0])
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    p, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [math.inf] * (m + 1)
        used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], math.inf, 0
            row = cost[i0 - 1]
            for j in range(1, m + 1):
                if not used[j]:
                    cur = row[j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out
