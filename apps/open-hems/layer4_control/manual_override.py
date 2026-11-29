"""
Layer 4: Generic External / Manual Override Detection & Window Suppression
==========================================================================
Detects when the Smart Grid mode in Home Assistant (`input_select.warmtepomp_smart_grid_modus`
or the physical relays S10S/S11S) was changed outside Open HEMS — for ANY mode
(forced_off, normal, advised_on, forced_on, max_on).

Contract:
  1. External change detection:
     Open HEMS persists the last Smart Grid option it commanded/confirmed
     (`hems_expected_option`) along with the planned end timestamp of that mode's
     window (`hems_expected_window_end_iso`) in `/config/open_hems_dispatch_state.json`.
     If the live HA state differs from `hems_expected_option`, a manual override
     is recorded immediately.
  2. Full planned-slot-window suppression:
     The overridden mode is suppressed for the ENTIRE planned window of that mode:
       - forced_off: end of the macro peak cluster covering now (prevents a
         second forced_off crest from being scheduled later in the same peak).
       - advised_on: end of the planned contiguous pre-heat window.
       - forced_on / max_on: end of the planned contiguous DHW run window.
       - normal / advised_off overridden to an active HA mode: holds the user's
         chosen mode until the next planned active mode transition (capped at
         150 min if the user manually selected forced_off).
  3. Cross-layer Single Source of Truth:
     Active suppressions are exposed to Layer 3 (`CentralPlanner`) so suppressed
     modes disappear from the canonical plan and charts, and enforced in Layer 4
     so the actuator never fights the homeowner.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple


SG_SELECT_ENTITY = "input_select.warmtepomp_smart_grid_modus"
SG_S10S_ENTITY = "switch.warmtepomp_smart_grid_1_s10s"
SG_S11S_ENTITY = "switch.warmtepomp_smart_grid_2_s11s"
MANUAL_OVERRIDES_STATE_KEY = "manual_overrides"

# Maximum safety cap if the user manually selects SG1 (Geforceerd uit)
MAX_MANUAL_FORCED_OFF_MINS = 150.0
# Fallback duration if the entire remaining horizon is normal and user picks an active mode
DEFAULT_USER_HOLD_FALLBACK_MINS = 120.0
# Minimum suppression window (1 quarter-hour slot)
MIN_OVERRIDE_WINDOW_MINS = 15.0
# Relay disagreement grace period so HA's input_select -> switch sync automation never false-triggers
RELAY_SYNC_GRACE_SECONDS = 10.0

MODE_TO_HA_OPTION: Dict[str, str] = {
    "forced_off": "Geforceerd uit",
    "normal": "Automatisch",
    "advised_off": "Automatisch",
    "advised_on": "Geadviseerd aan",
    "forced_on": "Geforceerd aan",
    "max_on": "Geforceerd aan",
    "forced_solar_boost_60": "Geforceerd aan",
    "forced_night_50": "Geforceerd aan",
    "forced_space_heating": "Geforceerd aan",
}

OPTION_TO_MODES: Dict[str, Tuple[str, ...]] = {
    "Geforceerd uit": ("forced_off",),
    "Automatisch": ("normal", "advised_off"),
    "Geadviseerd aan": ("advised_on",),
    "Geforceerd aan": ("forced_on", "max_on"),
}

RELAY_TO_OPTION: Dict[Tuple[bool, bool], str] = {
    (False, True): "Geforceerd uit",
    (False, False): "Automatisch",
    (True, False): "Geadviseerd aan",
    (True, True): "Geforceerd aan",
}


def _parse_iso(ts: Any) -> Optional[datetime]:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _norm_mode(mode: Any) -> str:
    val = getattr(mode, "value", mode)
    cleaned = str(val or "normal").strip().lower()
    if cleaned.startswith("standardizedstate."):
        cleaned = cleaned.split(".")[-1]
    return cleaned


def read_live_ha_option(states_map: Optional[Dict[str, Dict[str, Any]]]) -> Optional[str]:
    """
    Reads the current Smart Grid mode option from Home Assistant state.
    Primary source: `input_select.warmtepomp_smart_grid_modus`.
    Secondary check: physical S10S/S11S relays if they were flipped directly more than
    RELAY_SYNC_GRACE_SECONDS after `input_select.last_changed`.
    """
    if not states_map:
        return None

    sel_obj = states_map.get(SG_SELECT_ENTITY, {}) or {}
    sel_state = sel_obj.get("state")
    sel_opt = sel_state if sel_state in OPTION_TO_MODES else None
    sel_changed = _parse_iso(sel_obj.get("last_changed"))

    s10_obj = states_map.get(SG_S10S_ENTITY, {}) or {}
    s11_obj = states_map.get(SG_S11S_ENTITY, {}) or {}
    s10_raw = s10_obj.get("state")
    s11_raw = s11_obj.get("state")
    relay_opt: Optional[str] = None
    relay_changed: Optional[datetime] = None
    if s10_raw in ("on", "off") and s11_raw in ("on", "off"):
        relay_opt = RELAY_TO_OPTION.get((s10_raw == "on", s11_raw == "on"))
        t10 = _parse_iso(s10_obj.get("last_changed"))
        t11 = _parse_iso(s11_obj.get("last_changed"))
        if t10 and t11:
            relay_changed = max(t10, t11)
        else:
            relay_changed = t10 or t11

    if sel_opt is None:
        return relay_opt

    if (
        relay_opt is not None
        and relay_opt != sel_opt
        and relay_changed is not None
        and sel_changed is not None
        and (relay_changed - sel_changed).total_seconds() > RELAY_SYNC_GRACE_SECONDS
    ):
        return relay_opt

    return sel_opt


def compute_planned_window_end(
    plan: Any,
    cur_slot: Any,
    mode: str,
    now_utc: datetime,
    user_option: Optional[str] = None,
) -> datetime:
    """
    Computes the end timestamp of the full planned window for `mode` covering `now_utc`.
      - forced_off: end of the entire macro peak cluster in `plan.dynamic_peaks`
        (prevents re-planning a new forced_off block later in the same peak wave).
      - advised_on: end of the contiguous planned advised_on block.
      - forced_on / max_on: end of the contiguous planned DHW forced block.
      - normal / advised_off: start of the next planned active mode transition.
    """
    norm_m = _norm_mode(mode)
    step_mins = float(getattr(plan, "resolution_mins", 15) or 15) if plan is not None else 15.0
    step = timedelta(minutes=step_mins)
    min_end = now_utc + timedelta(minutes=max(MIN_OVERRIDE_WINDOW_MINS, step_mins))
    slots = list(getattr(plan, "slots", None) or []) if plan is not None else []

    start_idx = 0
    if cur_slot is not None and slots:
        try:
            start_idx = slots.index(cur_slot)
        except ValueError:
            cur_i = getattr(cur_slot, "slot_idx", 0)
            start_idx = max(0, min(len(slots) - 1, int(cur_i)))

    end_dt: Optional[datetime] = None

    if slots and norm_m == "forced_off":
        # Prefer the full macro peak cluster end from plan.dynamic_peaks
        peaks = list(getattr(plan, "dynamic_peaks", None) or [])
        for pk in peaks:
            if not isinstance(pk, dict):
                continue
            s_i = int(pk.get("start_idx", -1))
            e_i = int(pk.get("end_idx", -1))
            if 0 <= s_i <= start_idx <= e_i and e_i < len(slots):
                slot_end_dt = _parse_iso(getattr(slots[e_i], "dt_iso", None))
                if slot_end_dt is not None:
                    cand = slot_end_dt + step
                    if end_dt is None or cand > end_dt:
                        end_dt = cand
        # Fallback: scan contiguous forced_off / advised_off peak slots
        if end_dt is None:
            last_i = start_idx
            for i in range(start_idx, len(slots)):
                m_i = _norm_mode(getattr(slots[i], "mode_code", "normal"))
                if m_i in ("forced_off", "advised_off"):
                    last_i = i
                else:
                    break
            slot_end_dt = _parse_iso(getattr(slots[last_i], "dt_iso", None))
            if slot_end_dt is not None:
                end_dt = slot_end_dt + step

    elif slots and norm_m in ("forced_on", "max_on", "advised_on"):
        group = ("forced_on", "max_on") if norm_m in ("forced_on", "max_on") else ("advised_on",)
        last_i = start_idx
        for i in range(start_idx, len(slots)):
            m_i = _norm_mode(getattr(slots[i], "mode_code", "normal"))
            if m_i in group:
                last_i = i
            else:
                break
        slot_end_dt = _parse_iso(getattr(slots[last_i], "dt_iso", None))
        if slot_end_dt is not None:
            end_dt = slot_end_dt + step

    elif slots and norm_m in ("normal", "advised_off"):
        # Hold user's manual active mode until the next planned active mode transition
        for i in range(start_idx + 1, len(slots)):
            m_i = _norm_mode(getattr(slots[i], "mode_code", "normal"))
            if m_i not in ("normal", "advised_off"):
                next_dt = _parse_iso(getattr(slots[i], "dt_iso", None))
                if next_dt is not None:
                    end_dt = next_dt
                break
        if end_dt is None:
            end_dt = now_utc + timedelta(minutes=DEFAULT_USER_HOLD_FALLBACK_MINS)

    if end_dt is None or end_dt < min_end:
        end_dt = min_end

    # Hardware comfort safeguard: never hold a manual SG1 lockout beyond 150 min
    if user_option == "Geforceerd uit":
        cap_dt = now_utc + timedelta(minutes=MAX_MANUAL_FORCED_OFF_MINS)
        if end_dt > cap_dt:
            end_dt = cap_dt

    return end_dt


@dataclass(frozen=True)
class OverrideEvent:
    """Returned when a new external HA override is detected on the current tick."""
    overridden_mode: str
    overridden_option: str
    suppressed_modes: Tuple[str, ...]
    user_option: str
    hold_user_option: bool
    detected_at_iso: str
    until_iso: str
    reason: str


class ManualOverrideManager:
    """
    Single owner of external HA Smart Grid override detection & suppression state.
    All state is persisted atomically inside `dispatch_state` (PersistentState).
    """

    def __init__(self, dispatch_state: Any):
        self._state = dispatch_state

    def _load_blob(self) -> Dict[str, Any]:
        raw = self._state.get(MANUAL_OVERRIDES_STATE_KEY) if self._state else None
        if isinstance(raw, dict):
            blob = dict(raw)
        else:
            blob = {}
        blob.setdefault("hems_expected_option", None)
        blob.setdefault("hems_expected_mode", None)
        blob.setdefault("hems_expected_window_end_iso", None)
        if not isinstance(blob.get("active_suppressions"), list):
            blob["active_suppressions"] = []
        return blob

    def _save_blob(self, blob: Dict[str, Any]) -> None:
        if self._state:
            self._state.set(MANUAL_OVERRIDES_STATE_KEY, blob)

    @staticmethod
    def _prune_suppressions(suppressions: List[Dict[str, Any]], now_utc: datetime) -> Tuple[List[Dict[str, Any]], bool]:
        kept: List[Dict[str, Any]] = []
        changed = False
        for item in suppressions:
            if not isinstance(item, dict):
                changed = True
                continue
            until_dt = _parse_iso(item.get("until_iso"))
            if until_dt is not None and until_dt > now_utc:
                kept.append(item)
            else:
                changed = True
        return kept, changed

    def get_active_suppressions(self, now_utc: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Returns all currently active (non-expired) override suppressions."""
        now = now_utc or datetime.now(timezone.utc)
        blob = self._load_blob()
        kept, changed = self._prune_suppressions(blob["active_suppressions"], now)
        if changed:
            blob["active_suppressions"] = kept
            self._save_blob(blob)
        return kept

    def get_status_snapshot(self, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
        """Diagnostic snapshot for /api/health/consistency."""
        now = now_utc or datetime.now(timezone.utc)
        blob = self._load_blob()
        active, changed = self._prune_suppressions(blob["active_suppressions"], now)
        if changed:
            blob["active_suppressions"] = active
            self._save_blob(blob)
        return {
            "hems_expected_option": blob.get("hems_expected_option"),
            "hems_expected_mode": blob.get("hems_expected_mode"),
            "hems_expected_window_end_iso": blob.get("hems_expected_window_end_iso"),
            "active_count": len(active),
            "active_suppressions": active,
        }

    def reconcile_external_state(
        self,
        states_map: Optional[Dict[str, Dict[str, Any]]],
        plan: Any,
        cur_slot: Any,
        now_utc: Optional[datetime] = None,
    ) -> Optional[OverrideEvent]:
        """
        Compares the live Home Assistant Smart Grid state against what Open HEMS last
        commanded/confirmed. If changed externally, records a suppression covering the
        full planned window of the overridden mode and returns an OverrideEvent.
        """
        now = now_utc or datetime.now(timezone.utc)
        blob = self._load_blob()
        active, pruned = self._prune_suppressions(blob["active_suppressions"], now)
        blob["active_suppressions"] = active

        live_opt = read_live_ha_option(states_map)
        if live_opt is None:
            if pruned:
                self._save_blob(blob)
            return None

        expected_opt = blob.get("hems_expected_option")
        expected_mode = blob.get("hems_expected_mode")

        # First-boot adoption (no prior expected option stored): adopt cleanly without false trigger
        if expected_opt is None:
            adopted_mode = OPTION_TO_MODES[live_opt][0]
            blob["hems_expected_option"] = live_opt
            blob["hems_expected_mode"] = adopted_mode
            if plan is not None and cur_slot is not None:
                cur_m = _norm_mode(getattr(cur_slot, "mode_code", adopted_mode))
                if MODE_TO_HA_OPTION.get(cur_m, "Automatisch") == live_opt:
                    blob["hems_expected_mode"] = cur_m
                    blob["hems_expected_window_end_iso"] = compute_planned_window_end(
                        plan, cur_slot, cur_m, now
                    ).isoformat()
            self._save_blob(blob)
            return None

        # No external change
        if live_opt == expected_opt:
            # Keep window_end fresh if we are still in the same planned mode
            if plan is not None and cur_slot is not None and expected_mode:
                cur_m = _norm_mode(getattr(cur_slot, "mode_code", expected_mode))
                if MODE_TO_HA_OPTION.get(cur_m) == expected_opt:
                    stored_end = _parse_iso(blob.get("hems_expected_window_end_iso"))
                    plan_end = compute_planned_window_end(plan, cur_slot, cur_m, now)
                    if stored_end is None or plan_end > stored_end:
                        blob["hems_expected_window_end_iso"] = plan_end.isoformat()
                        pruned = True
            if pruned:
                self._save_blob(blob)
            return None

        # External manual change detected!
        overridden_mode = _norm_mode(expected_mode or OPTION_TO_MODES.get(expected_opt, ("normal",))[0])
        suppressed_modes = OPTION_TO_MODES.get(expected_opt, (overridden_mode,))
        stored_end = _parse_iso(blob.get("hems_expected_window_end_iso"))
        plan_end = compute_planned_window_end(plan, cur_slot, overridden_mode, now, user_option=live_opt)
        if stored_end is not None and stored_end > now:
            until_dt = max(stored_end, plan_end)
            if live_opt == "Geforceerd uit":
                cap_dt = now + timedelta(minutes=MAX_MANUAL_FORCED_OFF_MINS)
                until_dt = min(until_dt, cap_dt)
        else:
            until_dt = plan_end

        hold_user = (live_opt != "Automatisch")

        # If user explicitly switched BACK to a mode that was previously suppressed, clear that old suppression
        new_active: List[Dict[str, Any]] = []
        for s in active:
            if s.get("overridden_option") == live_opt:
                continue
            # Also replace any prior suppression for the same overridden_option or prior user_hold
            if s.get("overridden_option") == expected_opt:
                continue
            if hold_user and s.get("hold_user_option"):
                continue
            # If user manually switched back to Automatisch while a user_hold was active, drop that user_hold
            if not hold_user and s.get("hold_user_option"):
                continue
            new_active.append(s)

        reason = (
            f"Externe HA-override gedetecteerd: {expected_opt} ({overridden_mode}) -> {live_opt}. "
            f"Status '{overridden_mode}' onderdrukt voor het volledige geplande venster tot "
            f"{until_dt.astimezone().strftime('%H:%M')}."
        )

        # Only record a suppression if this wasn't simply cancelling a previous manual user hold back to Automatisch
        was_cancelling_user_hold = (
            not hold_user
            and any(s.get("hold_user_option") and s.get("user_option") == expected_opt for s in active)
        )
        if not was_cancelling_user_hold:
            new_active.append({
                "overridden_mode": overridden_mode,
                "suppressed_modes": list(suppressed_modes),
                "overridden_option": expected_opt,
                "user_option": live_opt,
                "hold_user_option": hold_user,
                "detected_at_iso": now.isoformat(),
                "until_iso": until_dt.isoformat(),
                "reason": reason,
            })

        blob["active_suppressions"] = new_active
        blob["hems_expected_option"] = live_opt
        blob["hems_expected_mode"] = OPTION_TO_MODES[live_opt][0]
        blob["hems_expected_window_end_iso"] = until_dt.isoformat()
        self._save_blob(blob)
        if self._state:
            self._state.set("last_dispatched_smart_grid_option", live_opt)

        return OverrideEvent(
            overridden_mode=overridden_mode,
            overridden_option=expected_opt,
            suppressed_modes=suppressed_modes,
            user_option=live_opt,
            hold_user_option=hold_user,
            detected_at_iso=now.isoformat(),
            until_iso=until_dt.isoformat(),
            reason=reason,
        )

    def apply_to_dispatch(
        self,
        requested_mode: str,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[str, Optional[str], bool]:
        """
        Filters Layer 4's requested mode against active external overrides.
        Returns (mode_to_execute, override_reason, is_user_hold).
        """
        now = now_utc or datetime.now(timezone.utc)
        norm_m = _norm_mode(requested_mode)
        active = self.get_active_suppressions(now)
        if not active:
            return norm_m, None, False

        # 1. Active user hold (user manually chose an active mode in HA): respect until window expires
        for s in active:
            if s.get("hold_user_option"):
                user_opt = s.get("user_option")
                sup_modes = set(s.get("suppressed_modes") or [])
                if user_opt in OPTION_TO_MODES and norm_m in sup_modes:
                    return OPTION_TO_MODES[user_opt][0], s.get("reason"), True

        # 2. Suppressed mode (user cancelled an active mode like forced_off / advised_on / forced_on)
        for s in active:
            sup_modes = set(s.get("suppressed_modes") or [])
            if norm_m in sup_modes:
                return "normal", s.get("reason"), False

        return norm_m, None, False

    def record_hems_dispatch(
        self,
        effective_mode: str,
        plan: Any,
        cur_slot: Any,
        now_utc: Optional[datetime] = None,
    ) -> None:
        """Records the confirmed Smart Grid state commanded by Open HEMS on this tick."""
        now = now_utc or datetime.now(timezone.utc)
        norm_m = _norm_mode(effective_mode)
        opt = MODE_TO_HA_OPTION.get(norm_m, "Automatisch")
        blob = self._load_blob()

        prev_opt = blob.get("hems_expected_option")
        prev_end = _parse_iso(blob.get("hems_expected_window_end_iso"))
        new_end = compute_planned_window_end(plan, cur_slot, norm_m, now)

        if prev_opt == opt and prev_end is not None and prev_end > now:
            window_end = max(prev_end, new_end)
        else:
            window_end = new_end

        blob["hems_expected_option"] = opt
        blob["hems_expected_mode"] = norm_m
        blob["hems_expected_window_end_iso"] = window_end.isoformat()
        self._save_blob(blob)
