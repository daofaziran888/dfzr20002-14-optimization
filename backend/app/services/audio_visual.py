"""影音布置领域服务：设备安装位置合规检查、信号线路连通性校验、试音供电核对。

影音设备的“调试试音”不再只检查展位有没有已核验回路，而是按供电回路和预约时段
计算可调试容量：同一回路并行试音的功率合计不得超过回路额定功率。
"""
from __future__ import annotations

import re
from typing import Any

from app.services import audio_debug
from app.services.base import BaseModuleService
from app.store import store


class AudioVisualService(BaseModuleService):
    MODULE = "audio_visual"
    ENTITY = "影音设备"
    OPERATION_TERM = "调试设备"
    LIST_FIELDS = [
        "设备型号", "设备编号", "设备功率", "供电回路", "安装位置", "信号线路",
        "候选时段", "确认时段", "试音凭据", "操作班组", "调试试音",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["设备型号", "安装位置", "信号线路"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "调试设备": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "提交试音": "待确认",
        "开机试音": "已确认",
        "重新办理": "已确认",
        "改接回路": "已确认",
        "撤回试音": "已撤回",
    }
    TRIAL_ACTIONS = {"提交试音", "开机试音", "重新办理", "改接回路", "撤回试音"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["electrical", "booth"]

    # ---------- 登记校验 ----------

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        model = str(values.get("设备型号", "")).strip()
        if not model:
            errors.append("设备型号不能为空")
        # 跨模块校验：影音设备备注说明应对应有效展位
        remark = str(values.get("备注说明", "")).strip()
        booth_no = self._booth_from_text(remark)
        if booth_no:
            booth = store.find_booth(booth_no)
            if booth is None:
                errors.append(f"展位 {booth_no} 不存在，请先登记展位")

        circuit_no = str(values.get("供电回路", "")).strip()
        if circuit_no:
            if audio_debug.find_circuit(circuit_no) is None:
                errors.append(f"供电回路 {circuit_no} 不存在，请先登记用电回路")
            power = audio_debug.parse_power(values.get("设备功率", "0"))
            if power <= 0:
                errors.append("试音设备功率必须大于0")
            candidates = audio_debug.split_slots(values.get("候选时段"))
            confirmed = audio_debug.normalize_slot(values.get("确认时段"))
            if not candidates and not confirmed:
                errors.append("试音预约至少需要一个候选时段（如 10:00 或 10:15）")
            if confirmed and candidates and confirmed not in candidates:
                errors.append(f"确认时段 {confirmed} 必须在候选时段内")
        return errors

    @staticmethod
    def _booth_from_text(text: str) -> str:
        match = re.search(r"BOOT-[A-Za-z0-9-]+", str(text or ""))
        return match.group(0) if match else ""

    # ---------- 动作 ----------

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return False, "影音设备不存在"

        if action == "调试设备" and not audio_debug.booking_circuit(entry):
            # 普通设备仍保留展位回路已核验的存在性门禁；
            # 试音预约设备的容量判断统一在 run_action 的开机里做，避免重复记录事件。
            booth_no = self._booth_from_text(entry.get("备注说明", ""))
            if booth_no:
                circuits = store.booth_electrical(booth_no)
                confirmed = [c for c in circuits if c.get("status") == "已确认"]
                if not confirmed:
                    return False, f"展位 {booth_no} 用电回路尚未核验，影音设备不可调试"
        return True, ""

    def run_action(
        self,
        entry_id: int,
        action: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        allowed, reason = self.validate_action(entry_id, action)
        if not allowed:
            return None, reason

        params = params or {}
        credential = params.get("凭据编号") or params.get("凭据") or None
        slot = params.get("时段") or None
        is_trial_booking = bool(audio_debug.booking_circuit(entry))
        if action in ("调试设备", "开机试音") and is_trial_booking:
            result = audio_debug.trial_power_on(entry, credential=credential, slot=slot)
        elif action == "提交试音":
            result = audio_debug.submit_trial(entry)
        elif action == "重新办理":
            result = audio_debug.reapply_trial(entry, slot=slot)
        elif action == "撤回试音":
            result = audio_debug.withdraw_trial(entry)
        elif action == "改接回路":
            target = str(params.get("目标回路") or entry.get("转接回路") or "").strip()
            if not target:
                return None, "改接回路需要提供目标回路（目标回路）"
            result = audio_debug.relocate_trial(entry, target, slot=slot)
        else:
            # 普通影音设备（没有供电回路/试音预约）仍走通用状态流转。
            return super().run_action(entry_id, action, params)

        if not result["ok"]:
            return None, result["reason"]
        store.rebuild_indices()
        return entry, result["reason"]

    # ---------- 统计 ----------

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        booth_linked = sum(1 for r in rows if "BOOT-" in str(r.get("备注说明", "")))
        trial_bookings = [
            r for r in rows
            if audio_debug.booking_circuit(r) and audio_debug.booking_active(r)
        ]
        base["booth_linked_count"] = booth_linked
        base["trial_booking_count"] = len(trial_bookings)
        base["trial_bookings"] = [
            {
                "booking_id": r.get("id"),
                "equipment": r.get("设备型号", ""),
                "circuit_no": audio_debug.booking_circuit(r),
                "power": audio_debug.booking_power(r),
                "candidates": audio_debug.candidate_slots(r),
                "confirmed_slot": audio_debug.normalize_slot(r.get("确认时段")),
                "state": r.get("调试试音", ""),
                "credential": r.get("试音凭据", ""),
                "operator": r.get("操作班组", ""),
            }
            for r in trial_bookings
        ]
        return base
