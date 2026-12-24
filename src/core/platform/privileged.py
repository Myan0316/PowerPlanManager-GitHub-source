"""Operation-scoped write routing: direct primitive, then one elevation session.

A write is first attempted with the current (normally non-elevated) token.  If
and only if the primitive reports a structured access-denied result, the target
state is re-read to prove nothing changed, and the same primitive is retried
through one short-lived helper session bound to this operation.  A partial
success or an unknown result never becomes a whole-business replay.
"""

from __future__ import annotations

from typing import Any

from core.platform import elevation

_LOCAL_CODES = {
    "access_denied": elevation.ElevationDenied,
    "policy_denied": elevation.ElevationPolicyDenied,
    "state_changed": elevation.OperationStateChanged,
    "unconfirmed": elevation.ElevationUnconfirmed,
    "validation": elevation.ElevationValidationError,
    "command_failed": elevation.ElevationDenied,
    "protocol_error": elevation.ElevationProtocolError,
    "cancelled": elevation.ElevationCancelled,
    "start_failed": elevation.ElevationStartFailed,
    "connect_timeout": elevation.ElevationConnectTimeout,
    "execution_timeout": elevation.ElevationExecutionTimeout,
    "crashed": elevation.ElevationCrashed,
}


def _translate(error: elevation.PrimitiveDenied,
               elevated: bool) -> elevation.ElevationError:
    if error.code == "access_denied" and elevated:
        return elevation.ElevationDenied(
            "系统拒绝写入（权限不足）。当前进程已具有管理员权限，"
            "不会递归请求授权。"
        )
    error_type = _LOCAL_CODES.get(error.code, elevation.ElevationDenied)
    if error.code == "access_denied":
        message = "系统拒绝写入（权限不足），没有重试更高权限。"
    else:
        message = str(error)
    return error_type(
        message, code=error.code, unconfirmed=error.unconfirmed
    )


class WriteSession:
    """One business operation's direct/helper write channel."""

    def __init__(self, config: elevation.SessionConfig, *, before_draft_dispatch=None):
        self.config = config.validate()
        if before_draft_dispatch is not None and self.config.operation != "draftCopy":
            raise ValueError("Visibility checks belong to the confirmed draft copy.")
        self._before_draft_dispatch = before_draft_dispatch
        self.elevated = elevation.is_process_elevated()
        self._client: elevation.ElevationClient | None = None
        self._draft_commands = None
        self._broken: elevation.ElevationError | None = None
        self._no_more_elevation = False
        self._closed = False

    def __enter__(self) -> "WriteSession":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False

    def _local(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        from core.platform import elevation_server  # avoids an import cycle
        if self.config.operation == "draftCopy":
            if self._draft_commands is None:
                self._draft_commands = elevation_server.DraftCopyCommands(self.config)
            return self._draft_commands.execute(self.config, command, payload,
                                                before_submit=self._draft_guard(command))
        return elevation_server.execute_local(self.config, command, payload)

    def _draft_guard(self, command):
        if command not in ("export", "duplicate") or self._before_draft_dispatch is None:
            return None

        def check():
            try:
                self._before_draft_dispatch()
            except ValueError as error:
                raise elevation.OperationStateChanged(str(error)) from error
        return check

    def _start_remote(self) -> None:
        if self._client is not None:
            return
        client = elevation.ElevationClient(self.config)
        client.start()
        self._client = client

    def _remote(self, command: str,
                payload: dict[str, Any]) -> dict[str, Any]:
        if check := self._draft_guard(command):
            check()
        self._start_remote()
        assert self._client is not None
        # UAC and connecting the helper can outlive the confirming window.
        if check is not None:
            check()
        return self._client.request(command, payload)

    def request(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._closed:
            raise elevation.ElevationStartFailed("写入会话已关闭。")
        if self._broken is not None:
            raise self._broken
        try:
            # Once authorised, finish the batch through the same bound helper.
            if self.config.operation in ("preset", "draftCopy") and self._client is not None:
                return self._remote(command, payload)
            return self._local(command, payload)
        except elevation.PrimitiveDenied as error:
            if error.code != "access_denied" or self.elevated:
                translated = _translate(error, self.elevated)
                if translated.unconfirmed:
                    self._broken = translated
                raise translated from error
            if self._draft_commands is not None and self._draft_commands.duplicated:
                # Do not adopt an already-created plan in a new helper. A
                # completed local duplication may only be finished locally.
                raise elevation.ElevationDenied("副本已建立但后续写入被拒绝；未重新申请授权。") from error
            # The primitive was refused.  Prove the target state was not
            # reached before asking for elevation; never replay a partial write.
            try:
                from core.platform import elevation_server
                elevation_server.assert_unchanged(self.config, command, payload)
            except elevation.ElevationError as state_error:
                self._broken = state_error
                raise
            if self._no_more_elevation:
                raise elevation.ElevationDenied(
                    "此前的 Windows 授权已取消或失败，本次不会再次请求授权。"
                    "写入未执行，请刷新核对后重试。",
                    code="access_denied",
                )
            try:
                return self._remote(command, payload)
            except elevation.ElevationError as elevation_error:
                if elevation_error.code in (
                        "cancelled", "start_failed", "connect_timeout"):
                    self._no_more_elevation = True
                if elevation_error.unconfirmed:
                    self._broken = elevation_error
                raise
        except elevation.ElevationError as error:
            if error.unconfirmed:
                self._broken = error
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._client is not None:
            self._client.close()
            self._client = None

    # -- typed primitive helpers -------------------------------------------

    def set_active(self, plan_id: str, expected_active: str
                   ) -> dict[str, Any]:
        return self.request("setactive", {
            "PlanId": plan_id, "ExpectedActive": expected_active,
        })

    def duplicate(self, source_id: str, new_id: str) -> dict[str, Any]:
        return self.request("duplicate", {
            "SourceId": source_id, "NewId": new_id,
        })

    def duplicate_reviewed(self, manifest):
        return self.request("duplicate", manifest)

    def rename(self, plan_id: str, name: str, expected_name: str
               ) -> dict[str, Any]:
        return self.request("changename", {
            "PlanId": plan_id, "Name": name, "ExpectedName": expected_name,
        })

    def delete(self, plan_id: str, expected_name: str) -> dict[str, Any]:
        return self.request("delete", {
            "PlanId": plan_id, "ExpectedName": expected_name,
        })

    def import_plan(self, new_id: str, staging_id: str) -> dict[str, Any]:
        return self.request("import", {
            "NewId": new_id, "StagingId": staging_id,
        })

    def set_value(self, side: str, value: int, expected_ac: int,
                  expected_dc: int) -> dict[str, Any]:
        return self.request("setvalue", {
            "PlanId": self.config.plan_id,
            "GroupId": self.config.group_id,
            "SettingId": self.config.setting_id,
            "Side": side,
            "Value": int(value),
            "ExpectedAc": int(expected_ac),
            "ExpectedDc": int(expected_dc),
        })

    def set_plan_value(self, plan_id: str, group_id: str, setting_id: str,
                       side: str, value: int, expected_ac: int,
                       expected_dc: int) -> dict[str, Any]:
        """Preset sessions write arbitrary settings of their bound new plan."""
        return self.request("setvalue", {
            "PlanId": plan_id,
            "GroupId": group_id,
            "SettingId": setting_id,
            "Side": side,
            "Value": int(value),
            "ExpectedAc": int(expected_ac),
            "ExpectedDc": int(expected_dc),
        })

    def set_visibility(self, mode: str, expected: int, target: int
                       ) -> dict[str, Any]:
        return self.request("visibility", {
            "GroupId": self.config.group_id,
            "SettingId": self.config.setting_id,
            "Mode": mode,
            "ExpectedValue": int(expected),
            "TargetValue": int(target),
        })


def open_session(operation: str, *, before_draft_dispatch=None, **binding) -> WriteSession:
    config = elevation.SessionConfig(operation=operation, **binding)
    return WriteSession(config, before_draft_dispatch=before_draft_dispatch)


__all__ = ["WriteSession", "open_session"]
