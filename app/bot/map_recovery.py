"""换图失败后只重连已确定的地图。这里不创建换图命令、好友请求或入服票。"""
import os


# 转发 pump 白名单事件时仍需限制载荷：旧事件含签名前缀、票面、拨号记录等。
_NUMBERS = frozenset("""
    level map_id source_map target_map external require_owner owner_in_roster
    candidates count index polls elapsed_ms owner_gone owner_left_room
    remote_disconnect_code terminal_message_type disconnect_code
""".split())
_STAGES = frozenset("""
    guard prepare registration install committed connect connected enter join_sent
    active retired aborted
""".split())


# 只转发本地定义的原因，不能用“像英文错误码”替代白名单。
_CAUSES = frozenset("""
    same_peer_update_not_available same_peer_real_roster_missing same_peer_account_changed
    same_peer_counter same_peer_update_scope_expired same_peer_command_changed
    same_peer_destination_engine_mismatch same_peer_unknown_identity local_registration_binding_invalid
    map_capture_not_configured map_capture_not_recorded_for_account map_capture_config_invalid
    map_spawn_variant_not_configured map_long_level_update_size map_long_own_level_conflict
    map_long_membership_changed map_long_lifecycle_transition map_long_delivery_unknown
    map_long_scope_inactive map_long_delivery_pending map_long_own_membership map_long_closed
    pending_server_rejection pending_unsupported_control pending_connect_timeout pending_enter_timeout
    pending_registration_failed pending_registration_timeout pending_join_failed
    pending_application_before_join server_move_superseded
""".split())


def known_cause(code):
    return code if isinstance(code, str) and code in _CAUSES else None


def pump_fields(event):
    fields = {k: v for k, v in event.items() if k in _NUMBERS and type(v) in (bool, int)}
    if isinstance(event.get("stage"), str) and event["stage"] in _STAGES:
        fields["stage"] = event["stage"]
    cause = known_cause(event.get("reason"))
    if cause is not None:
        fields["reason"] = cause
    return fields


def recoverable_scene(final, current):
    """旧连接上的部分登记绝不重放；只有未开始登记或已完整安装两端可重入。"""
    if (final.get("phase") != "failed" or final.get("transport_closed") is not True
            or final.get("error_code") != "same_peer_level_update_failed"
            or final.get("http_status") not in (None, 200)):
        return False
    stage = final.get("same_peer_failure_stage")
    if stage in ("guard", "prepare"):
        return final.get("same_peer_source_map") == current
    if stage == "committed":
        return final.get("same_peer_target_map") == current
    return False


class ReconnectBudget:
    """按 runner 共享一次预算；收到有效登记之后还要稳定运行五分钟才重置。"""

    def __init__(self, limit, cancel, log):
        self.limit = max(0, limit)
        self.cancel = cancel
        self.log = log
        self.attempts = 0
        self.awaiting = None

    def observe(self, state, segment, map_id):
        if (self.awaiting and state.get("phase") == "observing"
                and state.get("running") is True and state.get("enter_game_valid") is True
                and state.get("registration_transport_acked") is True):
            self.log("reconnect_registered", segment=segment, map_id=map_id,
                     reason=self.awaiting, retries=self.attempts)
            self.awaiting = None

    def wait(self, reason, map_id):
        if self.cancel.is_set():
            return False
        if self.attempts >= self.limit:
            self.log("stopped", reason="reconnect_limit", failure=reason,
                     map_id=map_id, retries=self.attempts)
            return False
        wait = min(120, 5 * 2 ** min(self.attempts, 5))
        self.attempts += 1
        self.awaiting = reason
        self.log("reconnect_wait", reason=reason, map_id=map_id,
                 seconds=wait, retries=self.attempts)
        if self.cancel.wait(wait):
            self.log("stopped", reason="reconnect_cancelled")
            return False
        return True

    def fresh(self, reason, args, ctl, overrides, rejoin_state, pending_relink, final):
        """只在旧段已清理后调用。切换种子失败可能只改了一半，调用方必须停机。"""
        if (self.cancel.is_set() or final.get("transport_closed") is not True
                or final.get("http_status") not in (None, 200)
                or (ctl is not None and (ctl.map_id != args.map
                    or getattr(ctl, "variant", None) != getattr(args, "variant", None)))):
            self.log("stopped", reason="scene_recovery_unsafe", map_id=args.map)
            return False
        overrides.pop("ticket", None)
        overrides.pop("fields", None)
        pending_relink.clear()
        for key in ("friend_try", "t96_retried", "leader_same_peer", "fast_until",
                    "switched_at", "tickets", "after_escort_until", "_t75_r3_until"):
            rejoin_state.pop(key, None)
        os.environ.pop("CLAUDEWORK_JOIN_QUICK", None)
        try:
            escort = getattr(ctl, "_escort_travel", None)
            if escort is not None:
                escort.preempt("scene_recovery")
                escort.drop_same_map_snapshot("scene_recovery")
            if ctl is not None:
                ctl.relink = ctl.last_social = None
        except Exception:
            self.log("stopped", reason="scene_cleanup_failed", map_id=args.map)
            return False
        return self.wait(reason, args.map)


class SceneInstallFailed(Exception):
    """控制器已经开始换种子，不能推断哪一图可用。"""


def switch_scene(args, target, variant, source, prepare, ctl, acceptor, cancel, log):
    """普通换图和好友票跨图共用：先准备，成功安装后才发布下一段地图。"""
    log("scene_switch", stage="prepare", source=source, source_map=args.map, target_map=target)
    seed, ground_ref = prepare(target, variant)
    if cancel.is_set():
        return False
    log("scene_switch", stage="install", source=source, source_map=args.map, target_map=target)
    try:
        if ctl is not None:
            escort = getattr(ctl, "_escort_travel", None)
            if escort is not None:
                escort.drop_same_map_snapshot(source)
            ctl.switch_map(seed, target, ground_ref=ground_ref, variant=variant, source=source)
        if acceptor is not None:
            acceptor.map_id = target
        args.map, args.variant = target, variant
    except Exception as exc:
        raise SceneInstallFailed from exc
    log("scene_switch", stage="installed", source=source, map_id=target)
    return True
