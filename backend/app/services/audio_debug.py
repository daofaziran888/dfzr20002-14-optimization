"""影音调试供电引擎：按已核验回路和设备试音预约计算可调试容量。

现有门禁只看“展位有没有已核验回路”，同一条回路上的多台设备仍可能同时开机，
造成同场试音冲突。这里把回路额定功率、每张预约的用电功率和时段放在一起算：

- 只有状态为“已确认”的回路才计入可调试容量；
- 同一回路同一时段并行试音的功率合计不得超过回路额定功率；
- 预约可带多个候选时段，但确认后只占用其中一个时段，不会在两个时段重复占容量；
- 设备改接后原回路占用立即释放，新回路按同一张预约继续占用，不新增一笔申请。
"""
from __future__ import annotations

import copy
import re
from typing import Any

from app.store import store

# 试音预约的进行态（“已试音/已完成/已撤回”不再占用时段容量）
TRIAL_WAITING = "待试音"
TRIAL_SCHEDULED = "已排期"
TRIAL_RUNNING = "试音中"
TRIAL_DEFERRED = "已延后"
TRIAL_FINISHED = "已试音"
TRIAL_RELEASED = "已完成"
TRIAL_WITHDRAWN = "已撤回"

OCCUPYING_TRIAL_STATES = {TRIAL_WAITING, TRIAL_SCHEDULED, TRIAL_RUNNING}
# “已延后”表示没拿到时段、正等容量释放；“已改接”本身不额外占原回路，
# 改接后按新回路和新时段重新计入。
# 已经确认具体时段的状态：参与“谁能在 10:00 开机”的判断
CONFIRMED_TRIAL_STATES = {TRIAL_SCHEDULED, TRIAL_RUNNING}

CIRCUIT_STATUS_VERIFIED = "已确认"


# ---------- 字段解析 ----------

def parse_power(value: Any) -> float:
    """从 '12'、'12kW'、'12000W' 之类的值里取出 kW 数。"""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "0").strip().lower().replace("kw", "").replace("w", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group()) if match else 0.0


def normalize_slot(value: Any) -> str:
    """把 '9:00'、'10：15'、'10:00-10:15' 统一成 'HH:MM'。"""
    text = str(value or "").strip().replace("：", ":")
    match = re.search(r"(\d{1,2})\s*:\s*(\d{2})", text)
    if not match:
        return ""
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def slot_minutes(slot: str) -> int | None:
    normalized = normalize_slot(slot)
    if not normalized:
        return None
    hour, minute = normalized.split(":")
    return int(hour) * 60 + int(minute)


def split_slots(value: Any) -> list[str]:
    """拆分候选时段，支持中英文逗号、斜杠、'或'、空白。"""
    text = str(value or "").replace("或", ",").replace("、", ",")
    parts = re.split(r"[,/;；\s]+", text)
    result: list[str] = []
    for part in parts:
        slot = normalize_slot(part)
        if slot and slot not in result:
            result.append(slot)
    return result


def candidate_slots(booking: dict[str, Any]) -> list[str]:
    slots = split_slots(booking.get("候选时段"))
    confirmed = normalize_slot(booking.get("确认时段"))
    if confirmed and confirmed not in slots:
        slots.append(confirmed)
    return slots


def effective_slots(booking: dict[str, Any]) -> list[str]:
    """预约实际会占用的时段：已确认时段优先，否则用候选时段做计划推演。"""
    confirmed = normalize_slot(booking.get("确认时段"))
    if confirmed:
        return [confirmed]
    return split_slots(booking.get("候选时段"))


INACTIVE_TRIAL_STATES = {TRIAL_FINISHED, TRIAL_RELEASED, TRIAL_WITHDRAWN, TRIAL_DEFERRED}


def booking_trial_state(booking: dict[str, Any]) -> str:
    return str(booking.get("调试试音", "")).strip()


def booking_active(booking: dict[str, Any]) -> bool:
    """预约是否仍占用回路容量。

    “已延后”“已试音”“已撤回”都不再占用；待试音/已排期/试音中占用。
    没有预约字段的普通影音设备不参与试音容量计算。
    """
    if str(booking.get("status", "")) == "已撤回":
        return False
    state = booking_trial_state(booking)
    if state in INACTIVE_TRIAL_STATES:
        return False
    if state in OCCUPYING_TRIAL_STATES:
        return True
    # 兼容没有“调试试音”状态字段的历史数据：有候选时段才算试音预约。
    return bool(effective_slots(booking))


def booking_circuit(booking: dict[str, Any]) -> str:
    return str(booking.get("供电回路", "")).strip()


def booking_power(booking: dict[str, Any]) -> float:
    return parse_power(booking.get("设备功率", "0"))


def booking_credential(booking: dict[str, Any]) -> str:
    return str(booking.get("试音凭据", "")).strip()


def booking_equipment_name(booking: dict[str, Any]) -> str:
    return str(booking.get("设备型号", "")).strip()


def find_circuit(circuit_no: str) -> dict[str, Any] | None:
    """按回路编号查用电配置记录；多条时优先返回已确认的一条。"""
    matches = [
        row for row in store.rows("electrical")
        if str(row.get("回路编号", "")) == str(circuit_no)
    ]
    if not matches:
        return None
    for row in matches:
        if row.get("status") == CIRCUIT_STATUS_VERIFIED:
            return row
    return matches[0]


def circuit_rating(circuit_no: str) -> float:
    circuit = find_circuit(circuit_no)
    return parse_power(circuit.get("额定功率", "0")) if circuit else 0.0


def circuit_verified(circuit_no: str) -> bool:
    circuit = find_circuit(circuit_no)
    return bool(circuit and circuit.get("status") == CIRCUIT_STATUS_VERIFIED)


def bookings_for_circuit(circuit_no: str) -> list[dict[str, Any]]:
    return [
        row for row in store.rows("audio_visual")
        if booking_circuit(row) == str(circuit_no).strip() and booking_active(row)
    ]


def _slots_overlap(left: str, right: str) -> bool:
    left_minutes = slot_minutes(left)
    right_minutes = slot_minutes(right)
    if left_minutes is None or right_minutes is None:
        return False
    # 一次试音按 15 分钟窗口计算，起点相同即视为并行。
    return left_minutes == right_minutes


# ---------- 单回路容量 ----------

def slot_load(
    circuit_no: str,
    slot: str,
    *,
    only_confirmed: bool = False,
    exclude_booking_id: int | None = None,
) -> dict[str, Any]:
    """返回某回路某时段已预约的功率合计。"""
    target = normalize_slot(slot)
    rated = circuit_rating(circuit_no)
    total = 0.0
    booked: list[dict[str, Any]] = []
    for booking in bookings_for_circuit(circuit_no):
        if exclude_booking_id is not None and int(booking.get("id", 0)) == exclude_booking_id:
            continue
        if only_confirmed and booking_trial_state(booking) not in CONFIRMED_TRIAL_STATES:
            continue
        slots = effective_slots(booking)
        if not any(_slots_overlap(target, candidate) for candidate in slots):
            continue
        power = booking_power(booking)
        total += power
        booked.append({
            "booking_id": booking.get("id"),
            "equipment": booking_equipment_name(booking),
            "power": power,
            "status": booking_trial_state(booking) or booking.get("status", ""),
            "slot": slots,
            "credential": booking_credential(booking),
            "operator": booking.get("操作班组", ""),
        })
    return {
        "circuit_no": circuit_no,
        "slot": target,
        "rated_power": rated,
        "booked_power": round(total, 3),
        "remaining": round(rated - total, 3),
        "over_limit": total > rated,
        "bookings": booked,
    }


def debug_capacity(circuit_no: str) -> dict[str, Any]:
    """按已核验回路和设备预约计算一条回路的可调试容量。

    返回每个时段的预约功率、剩余容量和是否超过回路额定上限，
    同时给出整条回路峰值的剩余可调试容量，便于用电配置统一展示。
    """
    circuit = find_circuit(circuit_no)
    if circuit is None:
        return {
            "ok": False,
            "circuit_no": circuit_no,
            "reason": f"供电回路 {circuit_no} 不存在",
            "rated_power": 0.0,
            "verified": False,
            "debug_capacity": 0.0,
            "remaining": 0.0,
            "remaining_capacity": 0.0,
            "peak_booked_power": 0.0,
            "peak_slot": "",
            "over_limit": False,
            "over_slots": [],
            "slot_loads": {},
            "bookings": [],
        }

    rated = parse_power(circuit.get("额定功率", "0"))
    verified = circuit.get("status") == CIRCUIT_STATUS_VERIFIED
    bookings = bookings_for_circuit(circuit_no)

    slot_loads: dict[str, dict[str, Any]] = {}
    for booking in bookings:
        for slot in effective_slots(booking):
            detail = slot_load(circuit_no, slot)
            slot_loads[slot] = {
                "slot": slot,
                "booked_power": detail["booked_power"],
                "remaining": detail["remaining"],
                "over_limit": detail["over_limit"],
                "bookings": detail["bookings"],
            }

    peak_slot = ""
    peak_load = 0.0
    for slot, detail in slot_loads.items():
        if detail["booked_power"] > peak_load:
            peak_load = detail["booked_power"]
            peak_slot = slot

    over_slots = sorted(slot for slot, detail in slot_loads.items() if detail["over_limit"])
    capacity = max(rated - peak_load, 0.0)
    reason = ""
    ok = True
    if not verified:
        ok = False
        reason = f"回路 {circuit_no} 尚未核验，可调试容量不可用"
        capacity = 0.0
    elif over_slots:
        ok = False
        reason = (
            f"回路 {circuit_no} 在 {'、'.join(over_slots)} 并行试音功率 "
            f"{peak_load}kW 超过额定 {rated}kW"
        )

    return {
        "ok": ok,
        "reason": reason,
        "circuit_no": circuit_no,
        "booth_no": circuit.get("所属展位", ""),
        "rated_power": rated,
        "verified": verified,
        "debug_capacity": round(capacity, 3),
        "remaining": round(capacity, 3),
        "remaining_capacity": round(capacity, 3),
        "peak_booked_power": round(peak_load, 3),
        "peak_slot": peak_slot,
        "over_limit": bool(over_slots),
        "over_slots": over_slots,
        "slot_loads": slot_loads,
        "bookings": [
            {
                "booking_id": booking.get("id"),
                "equipment": booking_equipment_name(booking),
                "power": booking_power(booking),
                "slots": effective_slots(booking),
                "candidates": candidate_slots(booking),
                "state": booking_trial_state(booking),
                "status": booking.get("status", ""),
                "credential": booking_credential(booking),
                "operator": booking.get("操作班组", ""),
            }
            for booking in bookings
        ],
        "circuit": circuit,
    }


def debug_capacity_all() -> list[dict[str, Any]]:
    """全部回路的可调试容量，用电配置总览用。"""
    return [
        debug_capacity(str(circuit.get("回路编号", "")))
        for circuit in store.rows("electrical")
        if circuit.get("回路编号")
    ]


def check_debug_capacity(
    circuit_no: str,
    power: Any = 0,
    slot: str | None = None,
    *,
    exclude_booking_id: int | None = None,
) -> dict[str, Any]:
    """校验一条回路在指定时段是否还能容纳新的试音功率。"""
    requested = parse_power(power)
    circuit = find_circuit(circuit_no)
    if circuit is None:
        return {"ok": False, "reason": f"供电回路 {circuit_no} 不存在", "quota": {}}
    if circuit.get("status") != CIRCUIT_STATUS_VERIFIED:
        return {
            "ok": False,
            "reason": f"回路 {circuit_no} 尚未核验，不能安排试音",
            "quota": {"circuit_no": circuit_no, "verified": False},
        }

    rated = parse_power(circuit.get("额定功率", "0"))
    if requested <= 0:
        return {"ok": False, "reason": "试音用电功率必须大于0", "quota": {}}

    if slot:
        target = normalize_slot(slot) or str(slot)
        load = slot_load(
            circuit_no, target, exclude_booking_id=exclude_booking_id)
        total = load["booked_power"] + requested
        if total > rated:
            return {
                "ok": False,
                "reason": (
                    f"回路 {circuit_no} 在 {target} 并行试音功率 "
                    f"{total}kW 超过额定 {rated}kW"
                ),
                "quota": {
                    "circuit_no": circuit_no,
                    "slot": target,
                    "rated_power": rated,
                    "booked_power": load["booked_power"],
                    "requested_power": requested,
                    "total_power": round(total, 3),
                    "remaining": round(rated - load["booked_power"], 3),
                    "bookings": load["bookings"],
                },
            }
        return {
            "ok": True,
            "reason": "",
            "quota": {
                "circuit_no": circuit_no,
                "slot": target,
                "rated_power": rated,
                "booked_power": load["booked_power"],
                "requested_power": requested,
                "total_power": round(total, 3),
                "remaining": round(rated - load["booked_power"], 3),
                "bookings": load["bookings"],
            },
        }

    if requested > rated:
        return {
            "ok": False,
            "reason": f"试音功率 {requested}kW 已超过回路 {circuit_no} 额定 {rated}kW",
            "quota": debug_capacity(circuit_no),
        }
    capacity = debug_capacity(circuit_no)
    if capacity["remaining"] < requested:
        return {
            "ok": False,
            "reason": (
                f"回路 {circuit_no} 可调试容量 {capacity['remaining']}kW "
                f"不足以安排 {requested}kW"
            ),
            "quota": capacity,
        }
    return {"ok": True, "reason": "", "quota": capacity}


# ---------- 冲突消解 ----------

def _sort_priority(booking: dict[str, Any]) -> tuple[int, int, int]:
    """已确认的时段不被打断；其余按候选时段少的先排，再按登记先后。

    已经排期的设备先保住自己的时段，避免后提交的申请把已获准的计划挤掉；
    都还没排期时，只剩一个可选时段的设备更不灵活，优先安排。
    """
    confirmed = 0 if normalize_slot(booking.get("确认时段")) else 1
    candidates = candidate_slots(booking)
    inflexible = 0 if len(candidates) <= 1 else 1
    return confirmed, inflexible, int(booking.get("id", 0))


def resolve_trial_conflict(
    circuit_no: str,
    slot: str,
    *,
    requested_by: int | None = None,
    requested_slot: str | None = None,
) -> dict[str, Any]:
    """核对同一回路同一时段谁能在场操作，以及延后的设备往哪放。

    规则：
    1. 已经排期的设备先保住自己的时段；
    2. 其余设备里候选时段少的优先（例如只剩 10:00 有人操作的调音台）；
    3. 有多时段选择的设备在不超额时原地安排，超额时顺延到可行候选时段；
    4. 没有任何可行候选时段的设备标记为延后待处理，等待改接或容量释放。

    requested_by / requested_slot 用于“某张预约此刻想改用另一个候选时段”的推演，
    这时它只按目标时段参与，不再按原确认时段重复占容量。
    """
    target = normalize_slot(slot) or str(slot)
    circuit = find_circuit(circuit_no)
    if circuit is None:
        return {"ok": False, "reason": f"供电回路 {circuit_no} 不存在", "allocated": [], "deferred": []}
    if circuit.get("status") != CIRCUIT_STATUS_VERIFIED:
        return {
            "ok": False,
            "reason": f"回路 {circuit_no} 尚未核验，不能安排试音",
            "allocated": [],
            "deferred": [],
        }

    rated = parse_power(circuit.get("额定功率", "0"))
    participants = []
    for booking in bookings_for_circuit(circuit_no):
        if requested_by is not None and int(booking.get("id", 0)) == int(requested_by):
            # 发起开机/改接的预约只按它此刻要用的时段参与，避免同一张预约重复占容量。
            slots = [normalize_slot(requested_slot) or target]
        else:
            # 其余设备按自己当前实际占用的时段参与：已排期看确认时段，
            # 未排期才按候选时段做计划推演。
            slots = effective_slots(booking)
        if any(_slots_overlap(target, candidate) for candidate in slots):
            participants.append(booking)
    participants.sort(key=_sort_priority)

    allocated: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    used = 0.0

    for booking in participants:
        power = booking_power(booking)
        if used + power <= rated:
            used += power
            allocated.append({
                "booking_id": booking.get("id"),
                "equipment": booking_equipment_name(booking),
                "power": power,
                "slot": target,
                "credential": booking_credential(booking),
                "operator": booking.get("操作班组", ""),
                "state": booking_trial_state(booking),
                "eligible": True,
            })
            continue

        booking_id = int(booking.get("id", 0))
        alternate = ""
        for candidate in candidate_slots(booking):
            if _slots_overlap(target, candidate):
                continue
            load = slot_load(circuit_no, candidate, exclude_booking_id=booking_id)
            if load["booked_power"] + power <= rated:
                alternate = candidate
                break
        deferred.append({
            "booking_id": booking.get("id"),
            "equipment": booking_equipment_name(booking),
            "power": power,
            "slot": alternate,
            "original_slot": target,
            "credential": booking_credential(booking),
            "operator": booking.get("操作班组", ""),
            "state": booking_trial_state(booking),
            "eligible": False,
            "handling": (
                f"顺延到 {alternate}" if alternate
                else "无可行备选时段，需改接独立回路或等待容量释放"
            ),
        })

    return {
        "ok": True,
        "circuit_no": circuit_no,
        "slot": target,
        "rated_power": rated,
        "planned_power": round(used, 3),
        "remaining": round(rated - used, 3),
        "conflict": len(deferred) > 0,
        "allocated": allocated,
        "deferred": deferred,
        "winners": [item["booking_id"] for item in allocated],
        "reason": "" if not deferred else (
            f"回路 {circuit_no} 在 {target} 只能安排 "
            f"{'、'.join(str(i['equipment']) for i in allocated) or '无设备'}，"
            f"{'、'.join(str(i['equipment']) for i in deferred)} 需延后"
        ),
    }


def circuit_conflicts(circuit_no: str) -> list[dict[str, Any]]:
    """列出某回路所有存在并行超额的时段及处理结论。"""
    capacity = debug_capacity(circuit_no)
    results: list[dict[str, Any]] = []
    for slot in sorted(capacity.get("slot_loads", {})):
        detail = capacity["slot_loads"][slot]
        if detail["over_limit"]:
            results.append(resolve_trial_conflict(circuit_no, slot))
    return results


def trial_conflicts() -> list[dict[str, Any]]:
    """全场试音冲突。"""
    results: list[dict[str, Any]] = []
    for circuit in store.rows("electrical"):
        circuit_no = str(circuit.get("回路编号", ""))
        if not circuit_no:
            continue
        results.extend(circuit_conflicts(circuit_no))
    return results


# ---------- 预约动作 ----------

def _event(action: str, booking: dict[str, Any], before: dict[str, Any], extra: dict[str, Any]) -> None:
    store.event_log.record(
        module="audio_visual",
        entry_id=int(booking.get("id", 0)),
        action=action,
        before=copy.deepcopy(before),
        after=copy.deepcopy(booking),
        extra={
            "booth_no": str(booking.get("备注说明", "")).split()[0] if booking.get("备注说明") else "",
            "circuit_no": booking_circuit(booking),
            **extra,
        },
    )


def submit_trial(booking: dict[str, Any]) -> dict[str, Any]:
    """提交/重投试音申请。同一张预约重复提交只算一笔占用。"""
    circuit_no = booking_circuit(booking)
    if not circuit_no:
        return {"ok": False, "reason": "试音预约缺少供电回路，不能提交"}
    if find_circuit(circuit_no) is None:
        return {"ok": False, "reason": f"供电回路 {circuit_no} 不存在"}
    if not circuit_verified(circuit_no):
        return {"ok": False, "reason": f"回路 {circuit_no} 尚未核验，不能提交试音申请"}
    candidates = candidate_slots(booking)
    if not candidates:
        return {"ok": False, "reason": "试音预约至少需要一个候选时段（如 10:00 或 10:15）"}
    if booking_power(booking) <= 0:
        return {"ok": False, "reason": "试音设备功率必须大于0"}
    if booking_power(booking) > circuit_rating(circuit_no):
        return {
            "ok": False,
            "reason": (
                f"设备功率 {booking_power(booking)}kW 超过回路 {circuit_no} "
                f"额定 {circuit_rating(circuit_no)}kW"
            ),
        }

    before = copy.deepcopy(booking)
    state = booking_trial_state(booking)
    if state in ("", TRIAL_WITHDRAWN, TRIAL_FINISHED, TRIAL_RELEASED):
        booking["调试试音"] = TRIAL_WAITING
        state = TRIAL_WAITING
    if state in (TRIAL_WAITING, TRIAL_DEFERRED):
        booking["status"] = "待确认"
        booking["pending"] = True
    # 已排期/试音中重复提交保持原状态，不重复占用容量。
    _event("提交试音", booking, before, {
        "candidates": candidates,
        "power": booking_power(booking),
        "idempotent": True,
    })
    capacity = debug_capacity(circuit_no)
    return {
        "ok": True,
        "reason": "试音预约已提交，原申请重投不重复占用回路",
        "booking": booking,
        "capacity": capacity,
        "circuit_no": circuit_no,
        "candidates": candidates,
        "state": booking_trial_state(booking),
    }


def trial_power_on(
    booking: dict[str, Any],
    credential: str | None = None,
    slot: str | None = None,
) -> dict[str, Any]:
    """凭试音凭据开机。返回是否获得该时段，以及延后设备如何处理。"""
    stored = booking_credential(booking)
    presented = str(credential or "").strip()
    if not stored:
        return {"ok": False, "reason": "该设备没有登记试音凭据，不能开机"}
    if presented and presented != stored:
        return {"ok": False, "reason": "试音凭据不匹配，不能开机"}

    circuit_no = booking_circuit(booking)
    if not circuit_no:
        return {"ok": False, "reason": "试音预约缺少供电回路"}
    if not circuit_verified(circuit_no):
        return {"ok": False, "reason": f"回路 {circuit_no} 尚未核验，不能开机试音"}

    candidates = candidate_slots(booking)
    target = normalize_slot(slot) or normalize_slot(booking.get("确认时段")) or ""
    if not target:
        if not candidates:
            return {"ok": False, "reason": "试音预约没有可用时段"}
        # 未指定时按候选时段顺序挑第一个，候选本身就是“任择一个”的语义。
        target = candidates[0]

    if candidates and target not in candidates:
        return {
            "ok": False,
            "reason": f"时段 {target} 不在该设备的获准时段 {('、'.join(candidates))} 内",
        }

    booking_id = int(booking.get("id", 0))
    # 用目标时段推演：该预约此刻只按目标时段参与，不重复占原时段容量。
    resolution = resolve_trial_conflict(
        circuit_no, target, requested_by=booking_id, requested_slot=target)
    winner = next(
        (item for item in resolution["allocated"]
         if int(item["booking_id"]) == booking_id),
        None,
    )
    defer = next(
        (item for item in resolution["deferred"]
         if int(item["booking_id"]) == booking_id),
        None,
    )

    before = copy.deepcopy(booking)
    if winner is not None:
        booking["确认时段"] = target
        booking["调试试音"] = TRIAL_RUNNING
        booking["status"] = "已确认"
        booking["pending"] = False
        booking["abnormal"] = False
        _event("开机试音", booking, before, {
            "slot": target, "power": booking_power(booking), "credential": stored,
            "result": "granted",
        })
        return {
            "ok": True,
            "reason": f"{booking_equipment_name(booking)} 获准在 {target} 开机试音",
            "booking": booking,
            "slot": target,
            "granted": True,
            "resolution": resolution,
            "capacity": debug_capacity(circuit_no),
        }

    booking["调试试音"] = TRIAL_DEFERRED
    booking["status"] = "待确认"
    booking["pending"] = True
    booking["abnormal"] = True
    # 若找到备选时段则顺延；否则保留目标时段待容量释放后重新办理。
    booking["确认时段"] = (defer or {}).get("slot") or target
    handling = defer["handling"] if defer else "该时段已被其他设备占用，需等待容量释放"
    if defer and defer.get("slot"):
        handling = f"顺延到 {defer['slot']}，可在该时段重新开机"
    _event("开机试音-延后", booking, before, {
        "slot": target, "power": booking_power(booking), "credential": stored,
        "result": "deferred", "handling": handling,
    })
    return {
        "ok": False,
        "reason": f"{booking_equipment_name(booking)} 在 {target} 无法开机：{handling}",
        "booking": booking,
        "slot": target,
        "granted": False,
        "handling": handling,
        "deferred_to": (defer or {}).get("slot", ""),
        "resolution": resolution,
        "capacity": debug_capacity(circuit_no),
    }


def reapply_trial(booking: dict[str, Any], slot: str | None = None) -> dict[str, Any]:
    """容量释放后重新办理剩余容量：只排期，不直接开机。"""
    circuit_no = booking_circuit(booking)
    if not circuit_no:
        return {"ok": False, "reason": "试音预约缺少供电回路"}
    if not circuit_verified(circuit_no):
        return {"ok": False, "reason": f"回路 {circuit_no} 尚未核验，不能办理试音"}
    candidates = candidate_slots(booking)
    target = normalize_slot(slot) or normalize_slot(booking.get("确认时段")) or ""
    if not target and candidates:
        target = candidates[0]
    if not target:
        return {"ok": False, "reason": "试音预约没有可用时段"}
    if candidates and target not in candidates:
        return {"ok": False, "reason": f"时段 {target} 不在获准候选时段内"}

    power = booking_power(booking)
    check = check_debug_capacity(
        circuit_no, power, target, exclude_booking_id=int(booking.get("id", 0)))
    if not check["ok"]:
        return {
            "ok": False,
            "reason": f"{booking_equipment_name(booking)} 无法办理 {target}：{check['reason']}",
            "capacity": debug_capacity(circuit_no),
        }

    before = copy.deepcopy(booking)
    booking["确认时段"] = target
    booking["调试试音"] = TRIAL_SCHEDULED
    booking["status"] = "已确认"
    booking["pending"] = False
    booking["abnormal"] = False
    _event("重新办理试音", booking, before, {
        "slot": target, "power": power, "result": "scheduled",
    })
    return {
        "ok": True,
        "reason": f"{booking_equipment_name(booking)} 已办理 {target} 的剩余容量",
        "booking": booking,
        "slot": target,
        "capacity": debug_capacity(circuit_no),
    }


def relocate_trial(
    booking: dict[str, Any],
    new_circuit: str,
    slot: str | None = None,
) -> dict[str, Any]:
    """设备拔离后改接回路：原回路占用立即释放，同一张预约在新回路继续生效。"""
    target_circuit = str(new_circuit or "").strip()
    if not target_circuit:
        return {"ok": False, "reason": "改接目标回路不能为空"}
    if find_circuit(target_circuit) is None:
        return {"ok": False, "reason": f"供电回路 {target_circuit} 不存在"}
    if not circuit_verified(target_circuit):
        return {"ok": False, "reason": f"回路 {target_circuit} 尚未核验，不能改接"}
    old_circuit = booking_circuit(booking)
    if target_circuit == old_circuit:
        return {"ok": False, "reason": f"设备已在回路 {old_circuit}，无需改接"}

    target_slot = normalize_slot(slot) or normalize_slot(booking.get("确认时段")) or ""
    if not target_slot:
        candidates = candidate_slots(booking)
        target_slot = candidates[0] if candidates else ""

    if target_slot:
        check = check_debug_capacity(
            target_circuit, booking_power(booking), target_slot,
            exclude_booking_id=int(booking.get("id", 0)))
        if not check["ok"]:
            return {
                "ok": False,
                "reason": f"改接失败：{check['reason']}",
                "capacity": check.get("quota", {}),
            }

    old_capacity_before = debug_capacity(old_circuit) if old_circuit else {}
    before = copy.deepcopy(booking)
    booking["供电回路"] = target_circuit
    if target_slot:
        booking["确认时段"] = target_slot
    booking["调试试音"] = TRIAL_SCHEDULED if target_slot else TRIAL_WAITING
    booking["status"] = "已确认" if target_slot else "待确认"
    booking["pending"] = not bool(target_slot)
    booking["abnormal"] = False
    _event("改接试音回路", booking, before, {
        "old_circuit": old_circuit,
        "new_circuit": target_circuit,
        "slot": target_slot,
        "released_power": booking_power(booking),
    })
    return {
        "ok": True,
        "reason": (
            f"{booking_equipment_name(booking)} 已从 {old_circuit} 改接 {target_circuit}，"
            f"原回路释放 {booking_power(booking)}kW"
        ),
        "booking": booking,
        "old_circuit": old_circuit,
        "new_circuit": target_circuit,
        "released_power": booking_power(booking),
        "old_capacity_before": old_capacity_before,
        "old_capacity": debug_capacity(old_circuit) if old_circuit else {},
        "new_capacity": debug_capacity(target_circuit),
    }


def withdraw_trial(booking: dict[str, Any]) -> dict[str, Any]:
    """撤回试音申请，释放该预约占用的回路容量。"""
    before = copy.deepcopy(booking)
    booking["调试试音"] = TRIAL_WITHDRAWN
    booking["status"] = "已撤回"
    booking["pending"] = False
    _event("撤回试音", booking, before, {"released_power": booking_power(booking)})
    return {"ok": True, "reason": "试音申请已撤回，回路占用已释放", "booking": booking}
