"""Translate validated remote commands into the shared timer transaction inputs."""

from solin.core.remote_control.timer import contracts as wire
from solin.core.remote_control.timer.contracts import TimerCommandError as Error
from solin.core.remote_control.timer.contracts import TimerCommandErrorCode as Code

from ..timer import commands as cmd
from ..timer.models import (
    MAX_PLANNED_PART_SECONDS,
    MIN_CUSTOM_PART_SECONDS,
    MIN_PLANNED_PART_SECONDS,
    MeetingType,
    PartState,
)
from ..timer.operations import TimerResult
from ..timer.snapshots import Plan


def outcome(result: TimerResult) -> Error | str | None:
    if not result.error:
        return result.created_schedule_id
    try:
        code = Code(result.error)
    except ValueError:
        code = Code.FAILED
    return Error(
        code,
        result.message or "The timer command could not be completed.",
        retryable=code is Code.SCHEDULE_STALE,
        available_seconds=result.available_seconds,
        requested_seconds=result.requested_seconds,
    )


def translate(command: wire.TimerRemoteCommand, plan: Plan) -> cmd.Command | Error:
    match command:
        case wire.ResetAllCommand():
            if not plan.custom:
                return Error(Code.BLOCKED, "Only custom timer schedules can be reset as a group.")
            return cmd.Run("reset_all")
        case wire.SetSectionCountCommand():
            if plan.custom or plan.meeting is not MeetingType.MIDWEEK:
                return Error(Code.BLOCKED, "Part count is only configurable on midweek meetings.")
            return cmd.ResizeSection(command.section, command.count)
        case wire.SetMeetingTypeCommand():
            return cmd.SelectMeeting(command.meeting_type)
        case wire.SelectMeetingScheduleCommand():
            return cmd.SelectMeeting(plan.meeting)
        case wire.SetPacingModeCommand():
            return cmd.SetPacing(command.mode)
        case wire.NavigateWeekCommand():
            return cmd.Week(command.target.value)
        case wire.CreateCustomScheduleCommand():
            return cmd.CreateSchedule(
                command.title, command.first_part_title, command.first_part_seconds or 0
            )
        case wire.DuplicateCustomScheduleCommand():
            return cmd.CustomSchedule(
                "duplicate", command.schedule_id, command.custom_revision, command.title
            )
        case wire.DeleteCustomScheduleCommand():
            return cmd.CustomSchedule("delete", command.schedule_id, command.custom_revision)
        case wire.SelectCustomScheduleCommand():
            return cmd.CustomSchedule("select", command.schedule_id, command.custom_revision)
        case wire.EditCustomScheduleCommand():
            return cmd.EditSchedule(
                command.schedule_id, command.custom_revision, command.action, dict(command.values)
            )
        case wire.ReplaceCustomScheduleEntriesCommand():
            return cmd.ReplaceEntries(command.schedule_id, command.custom_revision, command.entries)
        case wire.ReplaceCustomTimingSettingsCommand():
            settings = command.settings
            return cmd.SetTiming(
                command.schedule_id,
                command.custom_revision,
                start_time=settings["startTime"],
                end_time=settings["endTime"],
                untracked_seconds=settings.get("untrackedSeconds"),
                update_untracked="untrackedSeconds" in settings,
                weights=settings.get("weights"),
                before_parts=settings.get("beforeParts"),
                closing_seconds=settings.get("closingSeconds"),
                update_closing="closingSeconds" in settings,
            )

    if command.part_id is None:
        part = next((item for item in plan.parts() if item.state is PartState.RUNNING), None)
        if not part:
            return Error(Code.BLOCKED, "No timer part is running.")
    else:
        part = next((item for item in plan.parts() if item.id == command.part_id), None)
        if not part:
            return Error(Code.NOT_FOUND, "The timer part no longer exists.")
    match command:
        case wire.StartPartCommand():
            return cmd.Run("start", part.id)
        case wire.StopPartCommand():
            return cmd.Run("stop", part.id)
        case wire.ResetPartCommand():
            return cmd.Run("reset", part.id)
        case wire.AdjustPartCommand():
            if abs(command.delta_seconds) == 1:
                return cmd.Run("adjust", part.id, command.delta_seconds)
            if part.state is not PartState.IDLE:
                return Error(Code.BLOCKED, "This duration cannot be changed.")
            minimum = MIN_CUSTOM_PART_SECONDS if plan.custom else MIN_PLANNED_PART_SECONDS
            seconds = max(
                minimum, min(MAX_PLANNED_PART_SECONDS, part.planned_seconds + command.delta_seconds)
            )
            return cmd.EditPart(part.id, seconds=seconds)
        case wire.RenamePartCommand():
            return cmd.EditPart(part.id, command.title, restore_title=command.title is None)
        case wire.EditPartCommand():
            return cmd.EditPart(
                part.id,
                command.title,
                command.planned_seconds,
                restore_title=command.title_supplied and command.title is None,
            )
        case wire.SetPartSecondsCommand():
            return cmd.EditPart(part.id, seconds=command.planned_seconds)
