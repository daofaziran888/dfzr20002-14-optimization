/** 会展引擎专用类型 */

export interface EventRecord {
  id: number
  timestamp: number
  module: string
  entry_id: number
  action: string
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  extra: Record<string, unknown>
}

export interface SafetyStatus {
  ok: boolean
  reason: string
  total_inspections: number
  failed_inspections: Record<string, unknown>[]
}

export interface ElectricalQuota {
  booth_no: string
  design_load: number
  total_circuit_power: number
  over_draw: number
  circuits: Record<string, unknown>[]
}

export interface ExhibitionHistory {
  booth_no: string
  booth: Record<string, unknown> | null
  design: Record<string, unknown> | null
  events: EventRecord[]
  event_count: number
  current_safety: SafetyStatus
  current_electrical: { ok: boolean; reason: string; quota: ElectricalQuota }
  schedule_conflicts: Record<string, unknown>[]
}

export interface QuotaItem {
  venue: string
  venue_id: number
  ok: boolean
  reason: string
  quota: Record<string, unknown>
}

export interface PowerQuotaItem {
  ok: boolean
  reason: string
  quota: ElectricalQuota
}

export interface ScheduleConflict {
  transport_id: number
  exhibit: string
  arrival: string
  schedule_id: number
  event: string
  setup_start: string
  conflict: string
}

export interface QuotaSummary {
  area_quotas: QuotaItem[]
  power_quotas: PowerQuotaItem[]
  debug_capacities?: DebugCapacity[]
  trial_conflicts?: TrialConflict[]
  trial_conflict_count?: number
  schedule_conflicts: ScheduleConflict[]
  schedule_conflict_count: number
  dag_cycle: string[] | null
  dag_ok: boolean
  overall_ok: boolean
}

export interface DAGStatus {
  cycle: string[] | null
  has_cycle: boolean
  topological_order: string[]
  node_count: number
}

export interface HandoverResult {
  ok: boolean
  reason: string
  handover?: Record<string, unknown>
  validation?: Record<string, unknown>
}

export interface TrialBooking {
  booking_id: number
  equipment: string
  power: number
  slots: string[]
  candidates: string[]
  state: string
  status: string
  credential: string
  operator: string
}

export interface DebugCapacity {
  ok: boolean
  reason: string
  circuit_no: string
  booth_no: string
  rated_power: number
  verified: boolean
  debug_capacity: number
  remaining: number
  peak_booked_power: number
  peak_slot: string
  over_limit: boolean
  over_slots: string[]
  slot_loads: Record<string, { slot: string; booked_power: number; remaining: number; over_limit: boolean }>
  bookings: TrialBooking[]
}

export interface DebugCapacityOverview {
  circuits: DebugCapacity[]
  count: number
  conflicts: TrialConflict[]
}

export interface TrialAllocation {
  booking_id: number
  equipment: string
  power: number
  slot: string
  credential: string
  operator: string
  state: string
  eligible: boolean
  handling?: string
}

export interface TrialConflict {
  ok: boolean
  circuit_no: string
  slot: string
  rated_power: number
  planned_power: number
  remaining: number
  conflict: boolean
  allocated: TrialAllocation[]
  deferred: TrialAllocation[]
  winners: number[]
  reason: string
}

export interface TrialPowerOnResult {
  ok: boolean
  reason: string
  booking?: Record<string, unknown>
  slot?: string
  granted?: boolean
  handling?: string
  deferred_to?: string
  resolution?: TrialConflict
  capacity?: DebugCapacity
}