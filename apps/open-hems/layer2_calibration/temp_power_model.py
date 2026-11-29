"""
Layer 2: Dynamic Empirical Outdoor-Temperature vs. Power & Defrost Model
=========================================================================
Learns the heat pump's real space-heating electrical envelope directly from
historical InfluxDB telemetry instead of relying on hardcoded power ceilings
or static defrost assumptions:

  - Modulation floor (p10_w) per 2 °C outdoor temperature bin
  - Steady-state running power (p50_w) and mean power (mean_w) per bin
  - Startup / post-defrost surge power (p90_w) per bin
  - Empirical defrost frequency (events/hour) and extra recovery surge (kWh/event)
    detected from 1-minute telemetry in the frost/condensation zone (<= 5 °C)

Pure Layer 2 module: zero Home Assistant entity IDs, zero Layer 3/4 imports.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple


def _percentile(sorted_vals: Sequence[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return float(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f))


@dataclass(frozen=True)
class TempPowerBin:
    """Empirical heating power & defrost statistics for a single outdoor-temp bin."""
    t_center_c: float
    samples: int
    p10_w: float
    p50_w: float
    p90_w: float
    mean_w: float
    defrost_events_per_hour: Optional[float] = None
    defrost_extra_kwh: Optional[float] = None
    defrost_hours_observed: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "t_center_c": round(self.t_center_c, 2),
            "samples": int(self.samples),
            "p10_w": round(self.p10_w, 1),
            "p50_w": round(self.p50_w, 1),
            "p90_w": round(self.p90_w, 1),
            "mean_w": round(self.mean_w, 1),
            "defrost_events_per_hour": (
                round(self.defrost_events_per_hour, 3)
                if self.defrost_events_per_hour is not None
                else None
            ),
            "defrost_extra_kwh": (
                round(self.defrost_extra_kwh, 3)
                if self.defrost_extra_kwh is not None
                else None
            ),
            "defrost_hours_observed": round(self.defrost_hours_observed, 2),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> Optional["TempPowerBin"]:
        try:
            t_c = float(d["t_center_c"])
            samples = int(d.get("samples", 0))
            p10 = float(d["p10_w"])
            p50 = float(d["p50_w"])
            p90 = float(d["p90_w"])
            mean_w = float(d.get("mean_w", p50))
            if samples <= 0 or p50 <= 0:
                return None
            p10 = min(p10, p50)
            p90 = max(p90, p50)
            df_rate = d.get("defrost_events_per_hour")
            df_kwh = d.get("defrost_extra_kwh")
            return cls(
                t_center_c=t_c,
                samples=samples,
                p10_w=p10,
                p50_w=p50,
                p90_w=p90,
                mean_w=mean_w,
                defrost_events_per_hour=float(df_rate) if df_rate is not None else None,
                defrost_extra_kwh=float(df_kwh) if df_kwh is not None else None,
                defrost_hours_observed=float(d.get("defrost_hours_observed", 0.0)),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True)
class TempPowerPrediction:
    """Interpolated electrical power envelope and defrost burden at a given outdoor temperature."""
    outdoor_temp_c: float
    floor_kw: float
    steady_kw: float
    surge_kw: float
    mean_kw: float
    defrost_events_per_hour: float
    defrost_extra_kwh: float
    source: str  # "empirical" | "fallback"

    @property
    def defrost_extra_kw_avg(self) -> float:
        """Expected average extra electrical power (kW) from defrost recovery surges."""
        return self.defrost_events_per_hour * self.defrost_extra_kwh


class TempPowerModel:
    """
    Continuous, self-learning model mapping outdoor temperature (°C) to:
      - electrical modulation floor (kW)
      - steady-state running electrical power (kW)
      - startup / post-defrost recovery surge electrical power (kW)
      - empirical defrost rate (events/hour) and extra surge energy (kWh/event)
    """

    DEFAULT_BIN_WIDTH_C = 2.0
    MIN_SAMPLES_PER_BIN = 5
    MIN_ACTIVE_POWER_W = 350.0
    MAX_HEATING_OUTDOOR_TEMP_C = 16.0
    DEFROST_MAX_TEMP_C = 5.0
    MIN_DEFROST_HOURS_PER_BIN = 2.0
    PHYSICAL_MIN_FLOOR_KW = 0.55
    PHYSICAL_MAX_POWER_KW = 5.0

    # Smooth physical fallback parameters when no empirical bins exist yet
    FALLBACK_FLOOR_REF_10C_KW = 0.70
    FALLBACK_FLOOR_SLOPE_KW_PER_K = 0.055
    FALLBACK_STEADY_REF_10C_KW = 0.80
    FALLBACK_STEADY_SLOPE_KW_PER_K = 0.13
    FALLBACK_SURGE_REF_10C_KW = 1.25
    FALLBACK_SURGE_SLOPE_KW_PER_K = 0.18
    FALLBACK_DEFROST_PEAK_RATE_PER_H = 0.75
    FALLBACK_DEFROST_EXTRA_KWH = 0.17

    def __init__(
        self,
        bins: Optional[Sequence[TempPowerBin]] = None,
        bin_width_c: float = DEFAULT_BIN_WIDTH_C,
        trained_at: Optional[str] = None,
        days_history: int = 0,
    ):
        self.bin_width_c = float(bin_width_c)
        self.trained_at = trained_at
        self.days_history = int(days_history)
        self.bins: List[TempPowerBin] = sorted(list(bins or []), key=lambda b: b.t_center_c)

    @property
    def has_empirical_data(self) -> bool:
        return len(self.bins) > 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": "1.0",
            "bin_width_c": self.bin_width_c,
            "trained_at": self.trained_at,
            "days_history": self.days_history,
            "bins": [b.to_dict() for b in self.bins],
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "TempPowerModel":
        if not isinstance(data, dict):
            return cls()
        raw_bins = data.get("bins") or []
        parsed: List[TempPowerBin] = []
        for item in raw_bins:
            if isinstance(item, dict):
                b = TempPowerBin.from_dict(item)
                if b is not None:
                    parsed.append(b)
        return cls(
            bins=parsed,
            bin_width_c=float(data.get("bin_width_c", cls.DEFAULT_BIN_WIDTH_C)),
            trained_at=data.get("trained_at"),
            days_history=int(data.get("days_history", 0) or 0),
        )

    @classmethod
    def _bin_center(cls, temp_c: float, bin_width_c: float = DEFAULT_BIN_WIDTH_C) -> float:
        return math.floor(temp_c / bin_width_c) * bin_width_c + (bin_width_c / 2.0)

    @classmethod
    def _detect_defrosts_by_bin(
        cls,
        power_1m: Sequence[Tuple[float, float]],
        temp_by_bucket: Dict[int, float],
        bin_width_c: float = DEFAULT_BIN_WIDTH_C,
        temp_bucket_s: int = 900,
    ) -> Dict[float, Tuple[int, float, List[float]]]:
        """
        Detects defrost cycles and measures post-defrost recovery surge energy from
        1-minute active space-heating power telemetry.

        Returns per bin center: (n_defrosts, active_heating_hours, list_of_extra_surge_kwh).
        """
        if len(power_1m) < 35:
            return {}

        pts = sorted(power_1m, key=lambda x: x[0])

        def lookup_temp(ts_s: float) -> Optional[float]:
            b = int(ts_s // temp_bucket_s) * temp_bucket_s
            if b in temp_by_bucket:
                return temp_by_bucket[b]
            for delta in (-temp_bucket_s, temp_bucket_s, -2 * temp_bucket_s, 2 * temp_bucket_s):
                if (b + delta) in temp_by_bucket:
                    return temp_by_bucket[b + delta]
            return None

        # Partition into contiguous 1-minute active heating runs (power >= 500W, gaps <= 3 min)
        runs: List[List[Tuple[float, float]]] = []
        cur_run: List[Tuple[float, float]] = []
        for ts_s, pw in pts:
            if pw >= 450.0:
                if cur_run and (ts_s - cur_run[-1][0]) > 240.0:
                    if len(cur_run) >= 30:
                        runs.append(cur_run)
                    cur_run = []
                cur_run.append((ts_s, pw))
            else:
                # Allow short defrost reversal dips (<= 10 min) inside a continuous run
                if cur_run and (ts_s - cur_run[-1][0]) <= 600.0:
                    cur_run.append((ts_s, pw))
                else:
                    if len(cur_run) >= 30:
                        runs.append(cur_run)
                    cur_run = []
        if len(cur_run) >= 30:
            runs.append(cur_run)

        stats: Dict[float, List[Any]] = {}  # bin_c -> [n_defrosts, running_minutes, surge_kwh_list]

        for run in runs:
            n = len(run)
            # Count running minutes per temperature bin
            for ts_s, pw in run:
                t_c = lookup_temp(ts_s)
                if t_c is None:
                    continue
                bc = cls._bin_center(t_c, bin_width_c)
                entry = stats.setdefault(bc, [0, 0.0, []])
                entry[1] += 1.0

            # Detect defrost dips inside this continuous run
            i = 15
            last_defrost_idx = -30
            while i < n - 15:
                ts_i, pw_i = run[i]
                t_c = lookup_temp(ts_i)
                if t_c is None or t_c > cls.DEFROST_MAX_TEMP_C:
                    i += 1
                    continue
                if i - last_defrost_idx < 25:
                    i += 1
                    continue

                prev_vals = sorted(p for _, p in run[max(0, i - 15):i] if p >= 500.0)
                if len(prev_vals) < 8:
                    i += 1
                    continue
                base_w = _percentile(prev_vals, 50)
                if base_w < 1100.0:
                    i += 1
                    continue

                # Dip threshold: sharp drop below 65% of steady baseline (and < 1650W)
                dip_thresh = min(base_w * 0.65, 1650.0)
                if pw_i < dip_thresh:
                    # Find end of dip (2..15 min duration)
                    j = i + 1
                    while j < min(n, i + 16) and run[j][1] < base_w * 0.85:
                        j += 1
                    dip_mins = j - i
                    if 2 <= dip_mins <= 15 and j < n - 5:
                        post_window = [p for _, p in run[j:min(n, j + 25)]]
                        peak_post = max(post_window) if post_window else 0.0
                        # Confirm defrost recovery surge (re-ramping above steady baseline)
                        if peak_post >= max(base_w * 1.12, 2100.0):
                            bc = cls._bin_center(t_c, bin_width_c)
                            entry = stats.setdefault(bc, [0, 0.0, []])
                            entry[0] += 1
                            last_defrost_idx = j

                            # Measure extra surge energy in first 30 min after dip vs steady baseline
                            post30 = [p for _, p in run[j:min(n, j + 30)]]
                            steady_after = [p for _, p in run[min(n, j + 30):min(n, j + 55)] if p >= base_w * 0.75]
                            ref_steady = (
                                sum(steady_after) / len(steady_after)
                                if len(steady_after) >= 10
                                else base_w
                            )
                            extra_kwh = sum(max(0.0, p - ref_steady) for p in post30) / 60000.0
                            entry[2].append(max(0.03, min(0.80, extra_kwh)))
                            i = j + 5
                            continue
                i += 1

        out: Dict[float, Tuple[int, float, List[float]]] = {}
        for bc, (cnt, mins, surges) in stats.items():
            out[bc] = (int(cnt), float(mins) / 60.0, list(surges))
        return out

    @classmethod
    def fit_from_series(
        cls,
        power_15m: Dict[float, float],
        temp_15m: Dict[float, float],
        power_1m: Optional[Sequence[Tuple[float, float]]] = None,
        bin_width_c: float = DEFAULT_BIN_WIDTH_C,
        min_samples_per_bin: int = MIN_SAMPLES_PER_BIN,
        days_history: int = 0,
        trained_at: Optional[str] = None,
    ) -> "TempPowerModel":
        """
        Fits the empirical outdoor-temperature vs. power & defrost model from
        time-aligned 15-minute heating power & outdoor temperature maps (epoch_s -> value),
        plus optional 1-minute power telemetry for defrost cycle detection.
        """
        temp_buckets: Dict[int, float] = {int(round(ts)): float(t) for ts, t in temp_15m.items()}
        binned: Dict[float, List[float]] = {}

        for ts_raw, pw_raw in power_15m.items():
            if pw_raw is None or pw_raw < cls.MIN_ACTIVE_POWER_W:
                continue
            ts_int = int(round(ts_raw))
            t_c = temp_buckets.get(ts_int)
            if t_c is None:
                # Try nearest 15m bucket
                b15 = (ts_int // 900) * 900
                t_c = temp_buckets.get(b15)
            if t_c is None or not (-30.0 <= t_c <= cls.MAX_HEATING_OUTDOOR_TEMP_C):
                continue
            # Filter DHW 3-way valve transition bleed in mild weather (> 6 °C): real CV startups stay <= 3.0 kW
            if t_c > 6.0 and float(pw_raw) > 2800.0:
                continue
            bc = cls._bin_center(t_c, bin_width_c)
            binned.setdefault(bc, []).append(float(pw_raw))

        defrost_stats: Dict[float, Tuple[int, float, List[float]]] = {}
        if power_1m:
            # Build 15-min epoch lookup for defrost temp matching
            t15_norm = {(int(round(ts)) // 900) * 900: float(t) for ts, t in temp_15m.items()}
            defrost_stats = cls._detect_defrosts_by_bin(
                power_1m=power_1m,
                temp_by_bucket=t15_norm,
                bin_width_c=bin_width_c,
            )

        bins: List[TempPowerBin] = []
        for bc in sorted(binned.keys()):
            vals = sorted(binned[bc])
            if len(vals) < min_samples_per_bin:
                continue
            p10 = _percentile(vals, 10)
            p50 = _percentile(vals, 50)
            p90 = _percentile(vals, 90)
            mean_w = sum(vals) / len(vals)

            df_rate: Optional[float] = None
            df_kwh: Optional[float] = None
            df_hours = 0.0
            if bc > cls.DEFROST_MAX_TEMP_C:
                df_rate = 0.0
                df_kwh = 0.0
            elif bc in defrost_stats:
                n_df, hrs, surges = defrost_stats[bc]
                df_hours = hrs
                if hrs >= cls.MIN_DEFROST_HOURS_PER_BIN:
                    df_rate = max(0.0, min(2.0, n_df / hrs))
                    df_kwh = (sum(surges) / len(surges)) if surges else 0.0

            bins.append(
                TempPowerBin(
                    t_center_c=bc,
                    samples=len(vals),
                    p10_w=p10,
                    p50_w=p50,
                    p90_w=p90,
                    mean_w=mean_w,
                    defrost_events_per_hour=df_rate,
                    defrost_extra_kwh=df_kwh,
                    defrost_hours_observed=df_hours,
                )
            )

        return cls(
            bins=bins,
            bin_width_c=bin_width_c,
            trained_at=trained_at or datetime.now(timezone.utc).isoformat(),
            days_history=days_history,
        )

    @classmethod
    def _fallback_defrost(cls, outdoor_temp_c: float) -> Tuple[float, float]:
        """Smooth physical defrost rate & surge fallback when a cold bin lacks 1-min telemetry."""
        t = float(outdoor_temp_c)
        if t >= cls.DEFROST_MAX_TEMP_C or t <= -15.0:
            return 0.0, 0.0
        # Peaks near -1 °C (high moisture icing band -4..+3 °C), tapers smoothly to 0 at +5 °C and -15 °C
        if t >= -1.0:
            frac = max(0.0, (cls.DEFROST_MAX_TEMP_C - t) / (cls.DEFROST_MAX_TEMP_C - (-1.0)))
        else:
            frac = max(0.0, (t - (-15.0)) / (-1.0 - (-15.0)))
        rate = round(cls.FALLBACK_DEFROST_PEAK_RATE_PER_H * (frac ** 1.15), 3)
        return rate, (cls.FALLBACK_DEFROST_EXTRA_KWH if rate > 0.02 else 0.0)

    def _predict_defrost(self, t: float) -> Tuple[float, float]:
        if t >= self.DEFROST_MAX_TEMP_C:
            return 0.0, 0.0
        df_bins = [
            b for b in self.bins
            if b.defrost_events_per_hour is not None and b.defrost_extra_kwh is not None
            and b.t_center_c <= self.DEFROST_MAX_TEMP_C
        ]
        if not df_bins:
            return self._fallback_defrost(t)
        if t <= df_bins[0].t_center_c:
            return float(df_bins[0].defrost_events_per_hour or 0.0), float(df_bins[0].defrost_extra_kwh or 0.0)
        if t >= df_bins[-1].t_center_c:
            # Smooth linear taper from warmest defrost bin to 0 at DEFROST_MAX_TEMP_C
            b_last = df_bins[-1]
            span = max(0.5, self.DEFROST_MAX_TEMP_C - b_last.t_center_c)
            frac = max(0.0, (self.DEFROST_MAX_TEMP_C - t) / span)
            return round(float(b_last.defrost_events_per_hour or 0.0) * frac, 3), float(b_last.defrost_extra_kwh or 0.0)
        for i in range(len(df_bins) - 1):
            b0, b1 = df_bins[i], df_bins[i + 1]
            if b0.t_center_c <= t <= b1.t_center_c:
                w = (t - b0.t_center_c) / max(1e-6, b1.t_center_c - b0.t_center_c)
                rate = (b0.defrost_events_per_hour or 0.0) * (1.0 - w) + (b1.defrost_events_per_hour or 0.0) * w
                kwh = (b0.defrost_extra_kwh or 0.0) * (1.0 - w) + (b1.defrost_extra_kwh or 0.0) * w
                return round(max(0.0, rate), 3), round(max(0.0, kwh), 3)
        return self._fallback_defrost(t)

    def predict(
        self,
        outdoor_temp_c: float,
        fallback_params: Optional[Dict[str, Any]] = None,
    ) -> TempPowerPrediction:
        """Predicts electrical floor, steady, surge power (kW) and defrost burden at outdoor_temp_c."""
        t = float(outdoor_temp_c)

        if not self.bins:
            dt_below_10 = max(0.0, 10.0 - t)
            fp = fallback_params or {}
            floor_ref = float(fp.get("mod_floor_ref_10c_w", self.FALLBACK_FLOOR_REF_10C_KW * 1000.0)) / 1000.0
            floor_min = float(fp.get("mod_floor_min_w", 650.0)) / 1000.0
            floor_max = max(2.2, float(fp.get("mod_floor_max_w", 2400.0)) / 1000.0)
            floor_slope = max(0.03, float(fp.get("mod_floor_slope_w_per_k", 30.0)) / 1000.0)

            p_floor = max(floor_min, min(floor_max, floor_ref + floor_slope * dt_below_10))
            p_steady = max(
                p_floor,
                min(self.PHYSICAL_MAX_POWER_KW, self.FALLBACK_STEADY_REF_10C_KW + self.FALLBACK_STEADY_SLOPE_KW_PER_K * dt_below_10),
            )
            p_surge = max(
                p_steady,
                min(self.PHYSICAL_MAX_POWER_KW, self.FALLBACK_SURGE_REF_10C_KW + self.FALLBACK_SURGE_SLOPE_KW_PER_K * dt_below_10),
            )
            df_rate, df_kwh = self._fallback_defrost(t)
            return TempPowerPrediction(
                outdoor_temp_c=round(t, 2),
                floor_kw=round(p_floor, 3),
                steady_kw=round(p_steady, 3),
                surge_kw=round(p_surge, 3),
                mean_kw=round(p_steady, 3),
                defrost_events_per_hour=df_rate,
                defrost_extra_kwh=df_kwh,
                source="fallback",
            )

        # Interpolate / extrapolate across empirical bins
        if len(self.bins) == 1:
            b = self.bins[0]
            p10_w, p50_w, p90_w, mean_w = b.p10_w, b.p50_w, b.p90_w, b.mean_w
        elif t <= self.bins[0].t_center_c:
            # Cold-side linear extrapolation using coldest 2 bins (non-positive slope: colder >= warmer)
            b0, b1 = self.bins[0], self.bins[1]
            dt_span = max(0.5, b1.t_center_c - b0.t_center_c)
            dt_extra = b0.t_center_c - t  # positive
            s10 = max(0.0, min(200.0, (b0.p10_w - b1.p10_w) / dt_span))
            s50 = max(0.0, min(250.0, (b0.p50_w - b1.p50_w) / dt_span))
            s90 = max(0.0, min(300.0, (b0.p90_w - b1.p90_w) / dt_span))
            sm = max(0.0, min(250.0, (b0.mean_w - b1.mean_w) / dt_span))
            p10_w = b0.p10_w + s10 * dt_extra
            p50_w = b0.p50_w + s50 * dt_extra
            p90_w = b0.p90_w + s90 * dt_extra
            mean_w = b0.mean_w + sm * dt_extra
        elif t >= self.bins[-1].t_center_c:
            b = self.bins[-1]
            p10_w, p50_w, p90_w, mean_w = b.p10_w, b.p50_w, b.p90_w, b.mean_w
        else:
            p10_w = p50_w = p90_w = mean_w = self.bins[0].p50_w
            for i in range(len(self.bins) - 1):
                b0, b1 = self.bins[i], self.bins[i + 1]
                if b0.t_center_c <= t <= b1.t_center_c:
                    w = (t - b0.t_center_c) / max(1e-6, b1.t_center_c - b0.t_center_c)
                    p10_w = b0.p10_w * (1.0 - w) + b1.p10_w * w
                    p50_w = b0.p50_w * (1.0 - w) + b1.p50_w * w
                    p90_w = b0.p90_w * (1.0 - w) + b1.p90_w * w
                    mean_w = b0.mean_w * (1.0 - w) + b1.mean_w * w
                    break

        floor_kw = max(self.PHYSICAL_MIN_FLOOR_KW, min(self.PHYSICAL_MAX_POWER_KW, p10_w / 1000.0))
        steady_kw = max(floor_kw, min(self.PHYSICAL_MAX_POWER_KW, p50_w / 1000.0))
        surge_kw = max(steady_kw, min(self.PHYSICAL_MAX_POWER_KW, p90_w / 1000.0))
        mean_kw = max(floor_kw, min(self.PHYSICAL_MAX_POWER_KW, mean_w / 1000.0))
        df_rate, df_kwh = self._predict_defrost(t)

        return TempPowerPrediction(
            outdoor_temp_c=round(t, 2),
            floor_kw=round(floor_kw, 3),
            steady_kw=round(steady_kw, 3),
            surge_kw=round(surge_kw, 3),
            mean_kw=round(mean_kw, 3),
            defrost_events_per_hour=df_rate,
            defrost_extra_kwh=df_kwh,
            source="empirical",
        )
