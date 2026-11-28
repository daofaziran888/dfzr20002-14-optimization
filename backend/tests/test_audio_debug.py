"""影音调试供电核对：可调试容量、同场试音冲突、改接释放与重投幂等。

场景使用种子数据里的试音区：
- ELEC-C01-1（20kW）上同时有 12kW 扩音台（10:00/10:15 任选）和 10kW 调音台（只剩 10:00）；
- ELEC-C01-2（12kW）是旁边可改接的独立回路。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import audio_debug as ad
from app.services import service_for
from app.store import store

AMP_CIRCUIT = "ELEC-C01-1"
SPARE_CIRCUIT = "ELEC-C01-2"
AMP_ID = 3
MIX_ID = 4
AMP_CREDENTIAL = "TRIAL-AMP-0003"
MIX_CREDENTIAL = "TRIAL-MIX-0004"


class TrialTestCase(unittest.TestCase):
    def setUp(self):
        store.reset()
        self.amp = store.find("audio_visual", AMP_ID)
        self.mix = store.find("audio_visual", MIX_ID)


class TestDebugCapacity(TrialTestCase):
    def test_capacity_only_counts_verified_circuits(self):
        """只有已核验回路才给出可调试容量。"""
        verified = ad.debug_capacity(AMP_CIRCUIT)
        self.assertTrue(verified["verified"])
        # ELEC-A02-1 在种子里是待确认，不能作为可调试容量。
        unverified = ad.debug_capacity("ELEC-A02-1")
        self.assertFalse(unverified["ok"])
        self.assertFalse(unverified["verified"])
        self.assertEqual(unverified["remaining"], 0.0)

    def test_capacity_uses_booked_power_not_just_existence(self):
        """20kW 回路两条预约 12+10=22kW，并行超额必须显式报出。"""
        capacity = ad.debug_capacity(AMP_CIRCUIT)
        self.assertEqual(capacity["rated_power"], 20.0)
        self.assertEqual(capacity["peak_booked_power"], 22.0)
        self.assertEqual(capacity["peak_slot"], "10:00")
        self.assertTrue(capacity["over_limit"])
        self.assertFalse(capacity["ok"])
        self.assertIn("超过额定", capacity["reason"])

    def test_slot_load_reflects_parallel_bookings(self):
        """同一时段并行试音功率合计要能逐条展开。"""
        load = ad.slot_load(AMP_CIRCUIT, "10:00")
        self.assertEqual(load["booked_power"], 22.0)
        self.assertEqual({b["booking_id"] for b in load["bookings"]}, {AMP_ID, MIX_ID})
        self.assertTrue(load["over_limit"])
        self.assertEqual(load["remaining"], -2.0)

    def test_empty_slot_has_full_capacity(self):
        """没有预约的时段保留完整额定功率。"""
        load = ad.slot_load(AMP_CIRCUIT, "11:00")
        self.assertEqual(load["booked_power"], 0.0)
        self.assertEqual(load["remaining"], 20.0)

    def test_check_capacity_blocks_extra_parallel_power(self):
        """再往 10:00 塞设备应因并行合计超额被拒（12+9=21 > 20）。"""
        result = ad.check_debug_capacity(
            AMP_CIRCUIT, 9, "10:00", exclude_booking_id=MIX_ID)
        self.assertFalse(result["ok"])
        self.assertIn("超过额定", result["reason"])

    def test_check_capacity_reports_remaining(self):
        """同期段剩余容量按已预约功率扣减。"""
        result = ad.check_debug_capacity(
            AMP_CIRCUIT, 5, "10:00", exclude_booking_id=MIX_ID)
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(result["quota"]["booked_power"], 12.0)
        self.assertEqual(result["quota"]["remaining"], 8.0)

    def test_check_capacity_allows_room_after_exclusion(self):
        """把同一张预约排除后，12kW 在 20kW 回路上仍有 8kW 余量。"""
        result = ad.check_debug_capacity(
            AMP_CIRCUIT, 8, "10:00", exclude_booking_id=AMP_ID)
        self.assertTrue(result["ok"], result["reason"])

    def test_grade_capacity_reported_by_electrical(self):
        """用电配置侧能读到每条回路的可调试容量和冲突。"""
        electrical = service_for("electrical")
        snapshot = electrical.domain_snapshot()
        self.assertIn("debug_capacities", snapshot)
        self.assertGreater(len(snapshot["debug_capacities"]), 0)
        self.assertIn("trial_conflicts", snapshot)


class TestTrialConflictResolution(TrialTestCase):
    def test_conflict_reports_who_can_operate_at_ten(self):
        """10:00 只能安排已排期的 12kW 扩音台，10kW 调音台没有备选时段。"""
        result = ad.resolve_trial_conflict(AMP_CIRCUIT, "10:00")
        self.assertTrue(result["ok"])
        self.assertTrue(result["conflict"])
        self.assertEqual(result["winners"], [AMP_ID])
        self.assertEqual(result["planned_power"], 12.0)
        self.assertEqual(result["remaining"], 8.0)
        self.assertEqual([d["booking_id"] for d in result["deferred"]], [MIX_ID])
        self.assertIn("无可行备选时段", result["deferred"][0]["handling"])

    def test_conflict_ignores_non_overlapping_slot(self):
        """扩音台已排在 10:00 时不会同时占 10:15，10:15 不应报冲突。"""
        result = ad.resolve_trial_conflict(AMP_CIRCUIT, "10:15")
        self.assertFalse(result["conflict"])
        self.assertEqual(result["winners"], [])
        self.assertEqual(result["planned_power"], 0.0)

    def test_full_conflict_list_contains_only_over_limit_slots(self):
        """全场冲突列表只列出真正超额的时段。"""
        conflicts = ad.trial_conflicts()
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["circuit_no"], AMP_CIRCUIT)
        self.assertEqual(conflicts[0]["slot"], "10:00")

    def test_amp_can_choose_either_candidate_slot(self):
        """20kW 回路上的 12kW 扩音台在 10:00 或 10:15 都能开机（任择一个）。"""
        for slot in ("10:00", "10:15"):
            store.reset()
            booking = store.find("audio_visual", AMP_ID)
            result = ad.trial_power_on(booking, credential=AMP_CREDENTIAL, slot=slot)
            self.assertTrue(result["ok"], result["reason"])
            self.assertEqual(result["slot"], slot)
            self.assertEqual(booking["确认时段"], slot)

    def test_amp_choosing_later_slot_leaves_ten_open(self):
        """扩音台选 10:15 后，10:00 只剩 10kW 调音台，不再超额。"""
        result = ad.trial_power_on(self.amp, credential=AMP_CREDENTIAL, slot="10:15")
        self.assertTrue(result["ok"])
        ten = ad.debug_capacity(AMP_CIRCUIT)["slot_loads"]["10:00"]
        self.assertEqual(ten["booked_power"], 10.0)
        self.assertFalse(ten["over_limit"])

    def test_mixer_can_power_on_after_amp_moves_to_fifteen(self):
        """扩音台把工作时段让到 10:15，调音台就能在 10:00 开机。"""
        ad.trial_power_on(self.amp, credential=AMP_CREDENTIAL, slot="10:15")
        result = ad.trial_power_on(self.mix, credential=MIX_CREDENTIAL, slot="10:00")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(self.mix["调试试音"], "试音中")

    def test_power_on_outside_candidates_rejected(self):
        """不在获准候选时段内的开机请求应被拒。"""
        result = ad.trial_power_on(self.amp, credential=AMP_CREDENTIAL, slot="11:00")
        self.assertFalse(result["ok"])
        self.assertIn("不在该设备的获准时段", result["reason"])

    def test_each_team_uses_own_credential(self):
        """两班各自凭据试开机：扩音台拿到 10:00，调音台被延后。"""
        amp_result = ad.trial_power_on(self.amp, credential=AMP_CREDENTIAL, slot="10:00")
        self.assertTrue(amp_result["ok"])
        self.assertEqual(self.amp["调试试音"], "试音中")

        mix_result = ad.trial_power_on(self.mix, credential=MIX_CREDENTIAL, slot="10:00")
        self.assertFalse(mix_result["ok"])
        self.assertEqual(self.mix["调试试音"], "已延后")
        self.assertEqual(mix_result["deferred_to"], "")

    def test_wrong_credential_cannot_power_on(self):
        """凭据不匹配不能开机，也不改变预约状态。"""
        result = ad.trial_power_on(self.mix, credential="TRIAL-WRONG", slot="10:00")
        self.assertFalse(result["ok"])
        self.assertIn("凭据不匹配", result["reason"])
        self.assertEqual(self.mix["调试试音"], "待试音")

    def test_flexible_booking_yields_when_both_pending(self):
        """两班都还没排期时，只有 10:00 的调音台优先保住，扩音台顺延到 10:15。"""
        # 把扩音台也置为未排期、未确认时段，模拟两班同时提交。
        self.amp["调试试音"] = "待试音"
        self.amp["确认时段"] = ""
        self.amp["status"] = "待确认"
        result = ad.resolve_trial_conflict(AMP_CIRCUIT, "10:00")
        self.assertTrue(result["conflict"])
        self.assertEqual(result["winners"], [MIX_ID])
        self.assertEqual([d["booking_id"] for d in result["deferred"]], [AMP_ID])
        self.assertEqual(result["deferred"][0]["slot"], "10:15")
        self.assertIn("顺延到 10:15", result["deferred"][0]["handling"])

    def test_pending_flexible_amp_powers_on_at_fifteen(self):
        """未排期的扩音台在 10:00 被占后，可改在 10:15 开机。"""
        self.amp["调试试音"] = "待试音"
        self.amp["确认时段"] = ""
        result = ad.trial_power_on(self.amp, credential=AMP_CREDENTIAL, slot="10:15")
        self.assertTrue(result["ok"], result["reason"])

    def test_deferred_booking_does_not_hold_capacity(self):
        """被延后的预约不占回路容量，避免把后来者一起拖垮。"""
        ad.trial_power_on(self.mix, credential=MIX_CREDENTIAL, slot="10:00")
        self.assertEqual(self.mix["调试试音"], "已延后")
        load = ad.slot_load(AMP_CIRCUIT, "10:00")
        self.assertEqual([b["booking_id"] for b in load["bookings"]], [AMP_ID])


class TestResubmitIdempotency(TrialTestCase):
    def test_resubmit_same_booking_does_not_double_count(self):
        """原申请重投仍按一笔占用计，容量不因重复提交翻倍。"""
        before = ad.debug_capacity(AMP_CIRCUIT)["peak_booked_power"]
        for _ in range(3):
            result = ad.submit_trial(self.amp)
            self.assertTrue(result["ok"], result["reason"])
        after = ad.debug_capacity(AMP_CIRCUIT)["peak_booked_power"]
        self.assertEqual(before, after)

    def test_both_teams_submit_still_two_bookings(self):
        """两班都提交后仍只有两张预约、22kW，不会多出第三笔。"""
        self.assertTrue(ad.submit_trial(self.amp)["ok"])
        self.assertTrue(ad.submit_trial(self.mix)["ok"])
        capacity = ad.debug_capacity(AMP_CIRCUIT)
        self.assertEqual(len(capacity["bookings"]), 2)
        self.assertEqual(capacity["peak_booked_power"], 22.0)


class TestRelocationReleasesCapacity(TrialTestCase):
    def test_relocation_frees_original_circuit(self):
        """扩音台改接独立回路后，20kW 回路释放 12kW 占用。"""
        result = ad.relocate_trial(self.amp, SPARE_CIRCUIT, slot="10:15")
        self.assertTrue(result["ok"], result["reason"])
        self.assertEqual(self.amp["供电回路"], SPARE_CIRCUIT)
        self.assertEqual(result["released_power"], 12.0)

        old = ad.debug_capacity(AMP_CIRCUIT)
        self.assertEqual(
            [b["booking_id"] for b in old["bookings"]], [MIX_ID],
            "原回路只应剩下调音台预约")
        self.assertEqual(old["peak_booked_power"], 10.0)
        self.assertTrue(old["ok"])

        spare = ad.debug_capacity(SPARE_CIRCUIT)
        self.assertEqual(spare["peak_booked_power"], 12.0)
        self.assertEqual(spare["remaining"], 0.0)
        self.assertTrue(spare["ok"])

    def test_relocation_keeps_single_booking(self):
        """改接沿用同一张预约，不会在原回路和新回路各留一笔。"""
        ad.relocate_trial(self.amp, SPARE_CIRCUIT, slot="10:15")
        all_rows = [r for r in store.rows("audio_visual")
                    if ad.booking_circuit(r) in (AMP_CIRCUIT, SPARE_CIRCUIT)]
        amp_rows = [r for r in all_rows if r.get("设备编号") == "AUD-AMP-01"]
        self.assertEqual(len(amp_rows), 1)
        self.assertEqual(ad.booking_circuit(amp_rows[0]), SPARE_CIRCUIT)

    def test_mixer_can_reapply_after_release(self):
        """扩音台让出 20kW 回路后，调音台可以重新办理 10:00 的剩余容量。"""
        deferred = ad.trial_power_on(self.mix, credential=MIX_CREDENTIAL, slot="10:00")
        self.assertFalse(deferred["ok"])
        self.assertEqual(self.mix["调试试音"], "已延后")

        ad.relocate_trial(self.amp, SPARE_CIRCUIT, slot="10:15")
        reapply = ad.reapply_trial(self.mix, slot="10:00")
        self.assertTrue(reapply["ok"], reapply["reason"])
        self.assertEqual(self.mix["调试试音"], "已排期")
        self.assertEqual(self.mix["确认时段"], "10:00")

        capacity = ad.debug_capacity(AMP_CIRCUIT)
        self.assertEqual(capacity["peak_booked_power"], 10.0)
        self.assertEqual(capacity["remaining"], 10.0)
        self.assertEqual(ad.trial_conflicts(), [])

    def test_relocation_rejected_when_target_cannot_hold_power(self):
        """目标回路容量不够时拒绝改接，避免把冲突挪到别处。"""
        store.rows("electrical").append({
            "id": 999, "status": "已确认", "pending": False, "abnormal": False,
            "回路编号": "ELEC-TINY-1", "额定功率": "5", "所属展位": "BOOT-C01",
            "断路器型号": "C16/2P", "登记编号": "ELEC-0999", "负责人": "周电工",
            "生效版本": "v1.0", "备注说明": "临时小回路",
        })
        store.rebuild_indices()
        result = ad.relocate_trial(self.amp, "ELEC-TINY-1", slot="10:15")
        self.assertFalse(result["ok"])
        self.assertIn("超过额定", result["reason"])
        self.assertEqual(self.amp["供电回路"], AMP_CIRCUIT)

    def test_relocation_to_unverified_circuit_rejected(self):
        """未核验回路不能承接改接。"""
        result = ad.relocate_trial(self.amp, "ELEC-A02-1", slot="10:15")
        self.assertFalse(result["ok"])
        self.assertIn("尚未核验", result["reason"])
        self.assertEqual(self.amp["供电回路"], AMP_CIRCUIT)


class TestAudioVisualServiceIntegration(TrialTestCase):
    def test_submit_trial_action_through_service(self):
        """通过影音布置服务提交试音预约。"""
        service = service_for("audio_visual")
        entry, message = service.run_action(MIX_ID, "提交试音")
        self.assertIsNotNone(entry, message)
        self.assertIn("不重复占用", message)

    def test_power_on_action_requires_credential_param(self):
        """服务层开机试音会读取 params 里的凭据。"""
        service = service_for("audio_visual")
        entry, message = service.run_action(
            MIX_ID, "开机试音", {"凭据": MIX_CREDENTIAL, "时段": "10:00"})
        self.assertIsNone(entry)
        self.assertIn("无法开机", message)

    def test_relocate_action_moves_booking(self):
        """服务层改接回路后释放原回路占用。"""
        service = service_for("audio_visual")
        entry, message = service.run_action(
            AMP_ID, "改接回路", {"目标回路": SPARE_CIRCUIT, "时段": "10:15"})
        self.assertIsNotNone(entry, message)
        self.assertIn("释放 12", message)

    def test_snapshot_exposes_trial_bookings(self):
        """影音布置快照要带试音预约，供用电配置联动展示。"""
        snapshot = service_for("audio_visual").domain_snapshot()
        self.assertEqual(snapshot["trial_booking_count"], 2)
        circuit_nos = {b["circuit_no"] for b in snapshot["trial_bookings"]}
        self.assertEqual(circuit_nos, {AMP_CIRCUIT})


if __name__ == "__main__":
    unittest.main(verbosity=2)
